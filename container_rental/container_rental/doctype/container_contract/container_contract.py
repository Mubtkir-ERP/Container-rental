import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import add_days, add_months, flt, getdate, today


class ContainerContract(Document):
	def validate(self):
		self.compute_end_date()
		self.compute_items()
		self.compute_trips()
		self.compute_vat()
		self.set_contract_status()

	def compute_end_date(self):
		"""The user types a duration; the end date follows from the start (inclusive, minus 1 day)."""
		if not (self.start_date and self.contract_duration):
			return
		start = getdate(self.start_date)
		unit = self.duration_unit or "Months"
		months = {"Months": 1, "Years": 12}.get(unit)
		raw_end = (
			add_days(start, int(self.contract_duration))
			if months is None
			else add_months(start, int(self.contract_duration) * months)
		)
		self.end_date = add_days(raw_end, -1)

	def compute_vat(self):
		"""Shown on the contract for the client's benefit only — the real tax
		is posted by the Sales Invoice, so nothing here reaches the accounts."""
		if not self.apply_vat:
			self.vat_amount = 0
			self.total_with_vat = 0
			return
		self.vat_amount = flt(self.contract_value) * flt(self.vat_percent or 15) / 100
		self.total_with_vat = flt(self.contract_value) + flt(self.vat_amount)

	def compute_items(self):
		for item in self.items:
			item.total = flt(item.trips_count) * flt(item.price)
		self.contract_value = sum(flt(i.total) for i in self.items)

	def compute_trips(self):
		self.total_trips = sum(int(i.trips_count or 0) for i in self.items)
		self.consumed_trips = int(self.consumed_trips or 0)
		self.remaining_trips = self.total_trips - self.consumed_trips

	def set_contract_status(self):
		if self.end_date and getdate(self.end_date) < getdate(today()):
			self.contract_status = "Expire"
		else:
			self.contract_status = "Active"

	def on_submit(self):
		from container_rental.container_rental import customer_utils
		customer_utils.refresh_balance(self.client)

	def on_cancel(self):
		if self.consumed_trips:
			frappe.throw(_("Cannot cancel a contract that has executed trips ({0} trips)").format(self.consumed_trips))
		from container_rental.container_rental import customer_utils
		customer_utils.refresh_balance(self.client)

	def register_delivery(self, container):
		"""Called by Container Delivery.on_submit for contract-based deliveries."""
		if self.remaining_trips <= 0:
			frappe.msgprint(
				_("Notice: Contract {0} has exhausted its contracted trips — this delivery will be recorded as an extra trip").format(self.name)
			)
		self.db_set("consumed_trips", int(self.consumed_trips or 0) + 1)
		self.db_set("remaining_trips", int(self.total_trips or 0) - self.consumed_trips)
		self.db_set("last_container", container)

	def unregister_delivery(self):
		"""Reverse a cancelled contract delivery."""
		self.db_set("consumed_trips", max(0, int(self.consumed_trips or 0) - 1))
		self.db_set("remaining_trips", int(self.total_trips or 0) - self.consumed_trips)

	@frappe.whitelist()
	def renew_contract(self, new_end_date):
		"""S10 row action 'تجديد التعاقد' — extend the contract period."""
		if not set(frappe.get_roles()) & {"Container Manager", "System Manager"}:
			frappe.throw(_("Contract renewal requires Container Manager role"), frappe.PermissionError)
		if getdate(new_end_date) <= getdate(self.end_date):
			frappe.throw(_("Renewal date must be after the current end date"))
		old_end = self.end_date
		self.db_set("end_date", getdate(new_end_date))
		self.db_set("contract_status", "Active" if getdate(new_end_date) >= getdate(today()) else "Expire")
		self.db_set("expiry_alert_sent_on", None, update_modified=False)
		self.add_comment("Info", _("Contract renewed: end date extended from {0} to {1}").format(old_end, new_end_date))
		return self.end_date
