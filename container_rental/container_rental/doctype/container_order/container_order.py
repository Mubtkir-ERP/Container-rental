import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import add_days, get_url, getdate, now_datetime

from container_rental.container_rental import customer_utils, hr_utils, whatsapp

# Order-type / payment values are stored in English (per the team's data
# convention on the production site); Arabic is display-only via ar.csv.
SHORT_TERM = "Short Credit"
LONG_TERM = "Long Credit"
COD = "Cash"
# Mode of Payment names that mean deferred/credit payment (mixed naming in
# production: the legacy Arabic mode plus the English ones the team created)
CREDIT_MODES = ("آجل", "Credit", "D.Note")

STATUS_NEW = "New"
STATUS_AWAITING_TRANSFER = "Awaiting Transfer"
STATUS_AWAITING_DRIVER = "Awaiting Driver"
STATUS_ASSIGNED = "Assigned"
STATUS_DELIVERED = "Delivered"
STATUS_CANCELLED = "Cancelled"


def _require_roles(*roles):
	if not set(frappe.get_roles()) & set(roles + ("System Manager",)):
		frappe.throw(_("This action requires one of the roles: {0}").format("، ".join(roles)), frappe.PermissionError)


class ContainerOrder(Document):
	def validate(self):
		self.set_defaults()
		self.compute_end_date()
		self.validate_rental_days()
		self.validate_containers()

	def set_defaults(self):
		if not self.status:
			# get_doc(dict) does not apply field defaults — guard for API/script creation
			self.status = STATUS_NEW
		if not self.entered_by:
			self.entered_by = frappe.session.user
		if not self.rental_days and self.order_type != LONG_TERM:
			self.rental_days = frappe.db.get_single_value("Container Rental Settings", "default_rental_days") or 10

	def compute_end_date(self):
		if self.rental_start_date and self.rental_days:
			self.rental_end_date = add_days(getdate(self.rental_start_date), int(self.rental_days))
		elif not self.rental_days:
			self.rental_end_date = None

	def validate_rental_days(self):
		# Fixed duration is mandatory for cash/transfer clients; open-ended only for long-term credit
		if self.order_type != LONG_TERM and not self.rental_days:
			frappe.throw(_("Rental duration is required for Cash/Transfer and Short Credit orders"))

	def after_insert(self):
		# New flow: saving the order sends it straight to the drivers supervisor,
		# and the client gets the confirmation message.
		if self.status != STATUS_NEW:
			return  # e.g. rental-extension orders are inserted already closed
		self.db_set("status", STATUS_AWAITING_DRIVER)
		if self.flags.skip_supervisor_notification:
			return  # e.g. replacement orders go straight to the on-site driver
		# The client is messaged only when the driver confirms the delivery —
		# on save only the supervisor is notified to assign a driver.
		self.notify_supervisor_new_order(self.get_whatsapp_context())

	def notify_supervisor_new_order(self, context=None, returned_by=None):
		"""Drivers supervisor gets the order link the moment it is saved,
		so he can assign a driver (WhatsApp + in-system notification)."""
		supervisor_user, supervisor_name, supervisor_mobile = hr_utils.get_supervisor_contact(self.container_size)
		if not supervisor_user:
			return
		context = dict(context or self.get_whatsapp_context())
		context["driver_name"] = supervisor_name
		whatsapp.send_event("supervisor_new_order", supervisor_mobile, context, reference_doc=self)
		if returned_by:
			subject = _("Driver {0} returned order {1} — needs reassignment to another driver").format(
				hr_utils.get_employee_name(returned_by) or returned_by, self.name)
		else:
			subject = _("New order {0} awaiting driver assignment — {1}").format(self.name, context.get("client_name") or "")
		frappe.get_doc({
			"doctype": "Notification Log",
			"for_user": supervisor_user,
			"subject": subject,
			"email_content": _("Address: {0}").format(self.delivery_address or "-"),
			"document_type": "Container Order",
			"document_name": self.name,
			"type": "Alert",
		}).insert(ignore_permissions=True)

	def validate_containers(self):
		for fieldname, size, container in self._container_rows():
			if not container:
				continue
			info = frappe.db.get_value("Container", container, ["size", "status"], as_dict=True)
			if not info:
				continue
			if info.size != size:
				frappe.throw(_("Container {0} has size {1} which does not match requested size {2}").format(container, info.size, size))
			if self.status in (STATUS_NEW, STATUS_AWAITING_TRANSFER, STATUS_AWAITING_DRIVER) and info.status != "Available":
				frappe.throw(_("Container {0} is not available (status: {1})").format(container, info.status))

	def _container_rows(self):
		"""Yield (fieldname, size, container) for the primary + additional container rows."""
		rows = [("container", self.container_size, self.container)]
		for item in self.additional_containers or []:
			rows.append(("additional_containers", item.container_size, item.container))
		return rows

	# ── Status machine (section 3 routing) ──────────────────────────────────

	def _transition(self, from_statuses, to_status):
		if self.status not in from_statuses:
			frappe.throw(
				_("Cannot transition from current status ({0}) to {1}").format(self.status, to_status)
			)
		self.db_set("status", to_status)
		self.add_comment("Info", _("Order status changed to: {0}").format(to_status))

	@frappe.whitelist()
	def confirm_order(self):
		"""جديد → بانتظار تأكيد الحوالة (أجل قصير) أو بانتظار تحديد سائق (المسارين الآخرين)."""
		_require_roles("Customer Service", "Container Manager")
		target = STATUS_AWAITING_TRANSFER if self.order_type == SHORT_TERM else STATUS_AWAITING_DRIVER
		self._transition([STATUS_NEW], target)
		whatsapp.send_event(
			"order_confirmation",
			self.get_notify_mobile(),
			self.get_whatsapp_context(),
			reference_doc=self,
		)
		return target

	@frappe.whitelist()
	def confirm_transfer(self):
		"""Transfer follow-up confirms the bank transfer arrived (short-term orders only)."""
		_require_roles("Transfer Follow-up", "Container Manager")
		self._transition([STATUS_AWAITING_TRANSFER], STATUS_AWAITING_DRIVER)
		self.db_set("transfer_confirmed_by", frappe.session.user)
		self.db_set("transfer_confirmed_on", now_datetime())
		return STATUS_AWAITING_DRIVER

	@frappe.whitelist()
	def assign_driver(self, driver, vehicle=None):
		"""Driver supervisor (or office staff) assigns — or RE-assigns — the
		delivery driver. Re-assignment (e.g. the first driver's truck broke
		down) is allowed while the order is still مُسنَد لسائق; the order keeps
		a visible assignment counter and a timeline entry of the change."""
		_require_roles("Driver Supervisor", "Customer Service", "Container Manager")
		return self._do_assign_driver(driver, vehicle)

	def _do_assign_driver(self, driver, vehicle=None):
		"""Assignment core without the role gate — also used internally when a
		replacement order is auto-assigned to the on-site driver."""
		hr_utils.ensure_driver(driver)
		previous_driver = self.assigned_driver if self.status == STATUS_ASSIGNED else None
		if previous_driver:
			if previous_driver == driver:
				frappe.throw(_("Order is already assigned to this driver"))
			self._drop_unpaid_commission(previous_driver)
		else:
			self._transition([STATUS_AWAITING_DRIVER], STATUS_ASSIGNED)
		self.db_set("assigned_driver", driver)
		self.db_set("assignment_count", (self.assignment_count or 0) + 1)
		if vehicle:
			self.db_set("assigned_vehicle", vehicle)
		elif previous_driver:
			# On re-assignment the old truck is likely out of service — don't keep it
			self.db_set("assigned_vehicle", None)
		# The message is SENT FROM the WhatsApp number tied to this container
		# size (big truck / small truck instance) to the driver's own mobile.
		driver_mobile = hr_utils.get_employee_mobile(driver)
		sender_instance = frappe.db.get_value("Container Size", self.container_size, "whatsapp_instance")
		# Commission is a % of the order value, earned at assignment (not
		# invoicing) and follows the driver who will actually deliver.
		from container_rental.container_rental.doctype.driver_commission_entry.driver_commission_entry import (
			create_commission_entry,
		)
		create_commission_entry(driver, "Container Order", self.name, self.container, self.client,
			base_amount=self.rental_value, container_size=self.container_size)
		context = self.get_whatsapp_context()
		context["driver_name"] = hr_utils.get_employee_name(driver)
		whatsapp.send_event("driver_assignment", driver_mobile, context, reference_doc=self,
			instance=sender_instance)
		if previous_driver:
			self.add_comment("Info", _("Order reassigned from driver {0} to driver {1} by {2}").format(
				hr_utils.get_employee_name(previous_driver) or previous_driver,
				hr_utils.get_employee_name(driver) or driver,
				frappe.session.user,
			))
		return STATUS_ASSIGNED

	@frappe.whitelist()
	def driver_return_to_supervisor(self):
		"""The assigned driver hands the order back (e.g. a replacement order
		he cannot deliver): his unpaid commission is dropped and the size's
		supervisor is asked to assign another driver."""
		if self.status != STATUS_ASSIGNED:
			frappe.throw(_("Order is not in Assigned to Driver status"))
		roles = set(frappe.get_roles())
		if not roles & {"System Manager", "Container Manager", "Driver Supervisor"}:
			driver_user = frappe.db.get_value("Employee", self.assigned_driver, "user_id")
			if not driver_user or driver_user != frappe.session.user:
				frappe.throw(_("This order is assigned to another driver"), frappe.PermissionError)
		previous_driver = self.assigned_driver
		self._drop_unpaid_commission(previous_driver)
		self.db_set("assigned_driver", None)
		self.db_set("assigned_vehicle", None)
		self.db_set("status", STATUS_AWAITING_DRIVER)
		self.add_comment("Info", _("Driver {0} returned the order to supervisor for reassignment").format(
			hr_utils.get_employee_name(previous_driver) or previous_driver))
		self.notify_supervisor_new_order(returned_by=previous_driver)
		return STATUS_AWAITING_DRIVER

	def _drop_unpaid_commission(self, driver):
		"""Remove the replaced driver's unpaid commission entry for this order
		(the commission goes to the driver who actually delivers)."""
		for entry in frappe.get_all(
			"Driver Commission Entry",
			filters={
				"delivery_reference_doctype": "Container Order",
				"delivery_reference": self.name,
				"driver": driver,
				"payout_status": ("!=", "Paid Out"),
			},
			pluck="name",
		):
			frappe.delete_doc("Driver Commission Entry", entry, force=True, ignore_permissions=True)

	@frappe.whitelist()
	def cancel_order(self):
		_require_roles("Customer Service", "Container Manager")
		self._transition(
			[STATUS_NEW, STATUS_AWAITING_TRANSFER, STATUS_AWAITING_DRIVER, STATUS_ASSIGNED],
			STATUS_CANCELLED,
		)
		for entry in frappe.get_all("Driver Commission Entry",
			filters={"delivery_reference_doctype": "Container Order", "delivery_reference": self.name},
			pluck="name"):
			frappe.delete_doc("Driver Commission Entry", entry, force=True, ignore_permissions=True)
		return STATUS_CANCELLED

	@frappe.whitelist()
	def mark_payment_received(self, cash_box=None):
		"""Record collection of a credit / cash-on-delivery order amount."""
		_require_roles("Customer Service", "Transfer Follow-up", "Container Manager")
		self.db_set("payment_received", 1)
		self.db_set("payment_date", getdate())
		if cash_box:
			self.db_set("cash_box", cash_box)
		from container_rental.container_rental import customer_utils
		customer_utils.refresh_balance(self.client)
		return True

	def mark_delivered_if_complete(self):
		"""Called by Container Delivery.on_submit — closes the order when its
		deliveries are complete. Container numbers are often unknown until the
		driver is on site, so when none were pre-chosen the order closes once
		one delivery per requested container row is submitted."""
		delivered = frappe.get_all(
			"Container Delivery",
			filters={"order": self.name, "docstatus": 1},
			pluck="container",
		)
		expected = [c for _, _, c in self._container_rows() if c]
		if expected:
			done = set(expected) <= set(delivered)
		else:
			required = len(self._container_rows())  # primary + additional rows
			done = len(delivered) >= required
		if done and delivered:
			if not self.container:
				self.db_set("container", delivered[0])
			self.db_set("status", STATUS_DELIVERED)

	@frappe.whitelist()
	def driver_confirm_delivery(self, container, delivery_note_no=None, payment_method=None):
		"""The assigned driver confirms the drop-off from his limited view:
		he types the container number (known only on site), the payment method
		actually used (the client may pay differently than planned) and, for
		credit orders, the delivery-note book number. Creates + submits the
		Container Delivery behind the scenes."""
		if self.status != STATUS_ASSIGNED:
			frappe.throw(_("Order is not in Assigned to Driver status"))

		roles = set(frappe.get_roles())
		if not roles & {"System Manager", "Container Manager", "Driver Supervisor"}:
			driver_user = frappe.db.get_value("Employee", self.assigned_driver, "user_id")
			if not driver_user or driver_user != frappe.session.user:
				frappe.throw(_("This order is assigned to another driver"), frappe.PermissionError)

		container_name = frappe.db.get_value("Container", {"container_no": container}) or container
		info = frappe.db.get_value("Container", container_name, ["size", "status"], as_dict=True)
		if not info:
			frappe.throw(_("No container found with number {0}").format(container))
		if info.size != self.container_size:
			frappe.throw(_("Container {0} size is {1} and does not match order size {2}").format(
				container, info.size, self.container_size))
		if info.status != "Available":
			frappe.throw(_("Container {0} is not available (status: {1})").format(container, info.status))

		self.db_set("container", container_name)
		if delivery_note_no:
			self.db_set("delivery_note_no", delivery_note_no)
		# The driver's screen is read-only, so the method he picked on site
		# reaches the order only through this call
		if payment_method and payment_method != self.payment_method:
			previous = self.payment_method
			self.db_set("payment_method", payment_method)
			self.add_comment("Info", _("Driver changed payment method from {0} to {1}").format(
				previous or "-", payment_method))

		delivery = frappe.get_doc({
			"doctype": "Container Delivery",
			"order": self.name,
			"container": container_name,
			"driver": self.assigned_driver,
			"vehicle": self.assigned_vehicle,
			"delivery_datetime": now_datetime(),
		})
		delivery.flags.ignore_permissions = True
		delivery.insert()
		delivery.submit()
		return delivery.name

	@frappe.whitelist()
	def get_sales_invoice(self):
		"""Return the active (non-cancelled) Sales Invoice linked to this order, if any."""
		return _get_existing_sales_invoice(self.name)

	@frappe.whitelist()
	def make_sales_invoice(self):
		"""Draft Sales Invoice for a delivered order, carrying its data across:
		client, rental value, containers count, the driver's sales person, the
		payment method actually used, and the customer's/company's default tax
		template (applied here because a server-built invoice does not run the
		client-side party/company triggers that normally fetch it)."""
		_require_roles("Customer Service", "Transfer Follow-up", "Container Manager")
		if self.status != STATUS_DELIVERED:
			frappe.throw(_("Invoice creation is only available after delivery is completed"))

		existing = _get_existing_sales_invoice(self.name)
		if existing:
			frappe.throw(_("Sales Invoice {0} already exists for this order").format(existing))

		item_code = _ensure_rental_item()
		containers_count = len([c for _f, _s, c in self._container_rows() if c]) or 1

		invoice = frappe.new_doc("Sales Invoice")
		invoice.customer = self.client
		invoice.company = invoice.company or frappe.defaults.get_user_default("Company")
		_apply_party_and_tax_defaults(invoice, self.client)
		invoice.append("items", {
			"item_code": item_code,
			"qty": containers_count,
			"rate": frappe.utils.flt(self.rental_value),
			"description": _("Container rental — Order {0} — Container {1}").format(
				self.name, self.container or ""),
		})
		sales_person, _rate = hr_utils.get_commission_per_delivery(self.assigned_driver) if self.assigned_driver else (None, 0)
		if sales_person:
			invoice.append("sales_team", {"sales_person": sales_person, "allocated_percentage": 100})
		# Traceability + the collection method the driver actually used, so the
		# accountant sees it and the Payment Entry defaults to the same mode
		if invoice.meta.has_field("cr_container_order"):
			invoice.cr_container_order = self.name
		if invoice.meta.has_field("cr_payment_method") and self.payment_method:
			invoice.cr_payment_method = self.payment_method
		invoice.flags.ignore_permissions = True
		invoice.insert()
		self.add_comment("Info", _("Sales Invoice {0} created").format(invoice.name))
		return invoice.name

	def get_notify_mobile(self):
		"""Where this order's client-facing messages go: the representative's
		number when the order says so, otherwise the client's own."""
		if self.use_representative and self.representative_mobile:
			return self.representative_mobile
		return self.mobile_no or frappe.db.get_value("Customer", self.client, "mobile_no") or ""

	def get_whatsapp_context(self):
		client_name = frappe.db.get_value("Customer", self.client, "customer_name")
		mobile = self.get_notify_mobile()
		maps = self.google_maps_link or ""
		# Orders are often saved with only a map link — fall back to the
		# customer's saved location so the address line is never blank
		address = self.delivery_address or customer_utils.get_default_address(self.client) or ""
		return {
			"order_no": self.name,
			"order_link": get_url(f"/app/container-order/{self.name}"),
			"client_name": client_name,
			# aliases so hand-edited templates keep working
			"customer_name": client_name,
			"client_mobile": mobile,
			"customer_mobile": mobile,
			"mobile_no": mobile,
			"map_link": maps,
			"location_link": maps,
			"container_no": self.container or "",
			"container_size": self.container_size,
			"address": address,
			"google_maps_link": self.google_maps_link or "",
			"payment_method": self.payment_method or "",
			"rental_days": self.rental_days or "",
			"rental_value": self.rental_value or 0,
			"delivery_date": frappe.format(self.required_delivery_date, {"fieldtype": "Date"})
			if self.required_delivery_date
			else "",
			"delivery_time": self.delivery_time or "",
		}


def _get_existing_sales_invoice(order_name):
	"""Return the name of an existing non-cancelled Sales Invoice for this order, if any."""
	if not frappe.db.has_column("Sales Invoice", "cr_container_order"):
		return None
	return frappe.db.get_value(
		"Sales Invoice",
		{"cr_container_order": order_name, "docstatus": ("!=", 2)},
		"name",
	)


@frappe.whitelist()
def bulk_make_sales_invoices(orders):
	"""Create a separate Sales Invoice for each selected delivered order,
	even when multiple orders belong to the same customer."""
	_require_roles("Customer Service", "Transfer Follow-up", "Container Manager")
	if isinstance(orders, str):
		orders = frappe.parse_json(orders)
	if not orders:
		frappe.throw(_("Please select at least one order"))

	created = []
	skipped = []
	for order_name in orders:
		order = frappe.get_doc("Container Order", order_name)
		if order.status != STATUS_DELIVERED:
			skipped.append({"order": order_name, "reason": _("Not delivered")})
			continue
		existing = _get_existing_sales_invoice(order_name)
		if existing:
			skipped.append({"order": order_name, "reason": _("Already invoiced ({0})").format(existing)})
			continue
		inv_name = order.make_sales_invoice()
		created.append({"order": order_name, "invoice": inv_name})

	return {"created": created, "skipped": skipped}


def _apply_party_and_tax_defaults(invoice, customer):
	"""Pull the customer's selling defaults (price list, currency, payment terms,
	tax category) and fill the taxes table from the matching Tax Rule template
	or, failing that, the company's default Sales Taxes and Charges Template."""
	from erpnext.controllers.accounts_controller import (
		get_default_taxes_and_charges,
		get_taxes_and_charges,
	)

	if not invoice.company:
		invoice.company = frappe.db.get_value("Global Defaults", None, "default_company") or frappe.db.get_value("Company", {})

	details = _get_party_details(customer, invoice.company)
	for field in ("customer_group", "territory", "currency", "selling_price_list",
		"payment_terms_template", "tax_category", "debit_to", "taxes_and_charges"):
		value = details.get(field)
		if value and invoice.meta.has_field(field) and not invoice.get(field):
			invoice.set(field, value)

	if invoice.taxes_and_charges:
		rows = get_taxes_and_charges("Sales Taxes and Charges Template", invoice.taxes_and_charges) or []
	else:
		default = get_default_taxes_and_charges("Sales Taxes and Charges Template", company=invoice.company) or {}
		invoice.taxes_and_charges = default.get("taxes_and_charges")
		rows = default.get("taxes") or []
	for row in rows:
		invoice.append("taxes", row)


def _get_party_details(customer, company):
	"""Selling defaults for the customer. ERPNext changes this helper's
	signature between versions (15.122 dropped `ignore_permissions`), so only
	the arguments it actually accepts are passed, and a failure here degrades
	to an empty dict rather than blocking the invoice — the tax template is
	applied either way."""
	import inspect

	from erpnext.accounts.party import get_party_details

	kwargs = {
		"party": customer,
		"party_type": "Customer",
		"company": company,
		"doctype": "Sales Invoice",
		"ignore_permissions": True,
	}
	try:
		accepted = set(inspect.signature(get_party_details).parameters)
		if accepted and "kwargs" not in accepted:
			kwargs = {key: value for key, value in kwargs.items() if key in accepted}
	except (TypeError, ValueError):
		kwargs.pop("ignore_permissions", None)
	try:
		return get_party_details(**kwargs) or {}
	except Exception:
		frappe.log_error(title="Container Rental: get_party_details failed")
		frappe.clear_last_message()
		return {}


def _first_existing(doctype, names):
	for name in names:
		if frappe.db.exists(doctype, name):
			return name


def _ensure_rental_item():
	"""Get or create the service item used on rental Sales Invoices.
	Item Group and UOM names differ per site language (Arabic installs have
	no "All Item Groups"/"Nos"), so both are resolved from the database."""
	item_code = "Container Rental Service"
	if frappe.db.exists("Item", item_code):
		return item_code
	item_group = (
		_first_existing("Item Group", ["Services", "الخدمات"])
		or frappe.db.get_value("Item Group", {"is_group": 0})
		or frappe.db.get_value("Item Group", {"is_group": 1})
	)
	uom = (
		frappe.db.get_single_value("Stock Settings", "stock_uom")
		or _first_existing("UOM", ["Nos", "Unit", "وحدة", "PCs"])
		or frappe.db.get_value("UOM", {})
	)
	frappe.get_doc({
		"doctype": "Item",
		"item_code": item_code,
		"item_name": item_code,
		"item_group": item_group,
		"is_stock_item": 0,
		"is_sales_item": 1,
		"stock_uom": uom,
	}).insert(ignore_permissions=True)
	return item_code
