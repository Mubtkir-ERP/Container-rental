import frappe
from frappe import _
from frappe.utils import flt


def execute(filters=None):
	filters = filters or {}
	columns = get_columns()
	data = get_data(filters)
	report_summary = get_report_summary(data)
	return columns, data, None, None, report_summary


def get_columns():
	return [
		{
			"fieldname": "order_no",
			"label": _("Order No"),
			"fieldtype": "Link",
			"options": "Container Order",
			"width": 150,
		},
		{
			"fieldname": "customer_code",
			"label": _("Customer Code"),
			"fieldtype": "Link",
			"options": "Customer",
			"width": 140,
		},
		{
			"fieldname": "client_name",
			"label": _("Client Name"),
			"fieldtype": "Data",
			"width": 180,
		},
		{
			"fieldname": "order_date",
			"label": _("Order Date"),
			"fieldtype": "Date",
			"width": 115,
		},
		{
			"fieldname": "rental_value",
			"label": _("Rental Value"),
			"fieldtype": "Currency",
			"width": 120,
		},
		{
			"fieldname": "invoice_status",
			"label": _("Invoice Status"),
			"fieldtype": "Data",
			"width": 130,
		},
		{
			"fieldname": "invoice_no",
			"label": _("Invoice No"),
			"fieldtype": "Link",
			"options": "Sales Invoice",
			"width": 150,
		},
		{
			"fieldname": "payment_status",
			"label": _("Payment Status"),
			"fieldtype": "Data",
			"width": 120,
		},
		{
			"fieldname": "driver_name",
			"label": _("Driver Name"),
			"fieldtype": "Data",
			"width": 150,
		},
	]


def get_data(filters):
	conditions = ["o.docstatus < 2", "o.status != 'Cancelled'"]
	values = {}

	if filters.get("client"):
		conditions.append("o.client = %(client)s")
		values["client"] = filters["client"]
	if filters.get("from_date"):
		conditions.append("COALESCE(o.rental_start_date, DATE(o.creation)) >= %(from_date)s")
		values["from_date"] = filters["from_date"]
	if filters.get("to_date"):
		conditions.append("COALESCE(o.rental_start_date, DATE(o.creation)) <= %(to_date)s")
		values["to_date"] = filters["to_date"]

	has_invoice_link = frappe.db.has_column("Sales Invoice", "cr_container_order")
	if has_invoice_link:
		invoice_select = """
			si.name AS invoice_no,
			si.docstatus AS invoice_docstatus,
			si.grand_total AS invoice_total,
			si.outstanding_amount AS invoice_outstanding
		"""
		invoice_join = """
			LEFT JOIN `tabSales Invoice` si ON si.name = (
				SELECT s.name
				FROM `tabSales Invoice` s
				WHERE s.cr_container_order = o.name AND s.docstatus != 2
				ORDER BY s.docstatus DESC, s.creation DESC
				LIMIT 1
			)
		"""
	else:
		invoice_select = """
			NULL AS invoice_no,
			NULL AS invoice_docstatus,
			0 AS invoice_total,
			0 AS invoice_outstanding
		"""
		invoice_join = ""

	rows = frappe.db.sql(
		f"""
		SELECT
			o.name AS order_no,
			o.client AS customer_code,
			COALESCE(cl.customer_name, o.client) AS client_name,
			COALESCE(o.rental_start_date, DATE(o.creation)) AS order_date,
			o.rental_value,
			o.payment_received,
			emp.employee_name AS driver_name,
			{invoice_select}
		FROM `tabContainer Order` o
		LEFT JOIN `tabCustomer` cl ON cl.name = o.client
		LEFT JOIN `tabEmployee` emp ON emp.name = o.assigned_driver
		{invoice_join}
		WHERE {" AND ".join(conditions)}
		ORDER BY order_date DESC, o.creation DESC
		""",
		values,
		as_dict=True,
	)

	invoice_status_filter = filters.get("invoice_status")
	payment_status_filter = filters.get("payment_status")
	result = []

	for row in rows:
		if not row.invoice_no:
			invoice_status = "Not Invoiced"
		elif row.invoice_docstatus == 0:
			invoice_status = "Draft"
		else:
			invoice_status = "Invoiced"

		if row.invoice_no and row.invoice_docstatus == 1:
			inv_total = flt(row.invoice_total)
			outstanding = max(0.0, flt(row.invoice_outstanding))
			paid = max(0.0, inv_total - outstanding)
			invoiced_unpaid = outstanding
			if outstanding <= 0:
				payment_status = "Paid"
			elif paid > 0:
				payment_status = "Partly Paid"
			else:
				payment_status = "Unpaid"
		else:
			invoiced_unpaid = 0.0
			rental_val = flt(row.rental_value)
			if row.payment_received:
				payment_status = "Paid"
				paid = rental_val
				outstanding = 0.0
			else:
				payment_status = "Unpaid"
				paid = 0.0
				outstanding = rental_val

		if invoice_status_filter and invoice_status != invoice_status_filter:
			continue
		if payment_status_filter and payment_status != payment_status_filter:
			continue

		row["invoice_status"] = invoice_status
		row["payment_status"] = payment_status
		row["_paid_amount"] = paid
		row["_unpaid_amount"] = outstanding
		row["_invoiced_unpaid_amount"] = invoiced_unpaid
		result.append(row)

	return result


def get_report_summary(data):
	total_orders = len(data)
	total_value = sum(flt(d.get("rental_value")) for d in data)
	total_paid = sum(flt(d.get("_paid_amount")) for d in data)
	total_unpaid = sum(flt(d.get("_unpaid_amount")) for d in data)
	total_invoiced_unpaid = sum(flt(d.get("_invoiced_unpaid_amount")) for d in data)

	return [
		{
			"value": total_orders,
			"label": _("Total Orders"),
			"datatype": "Int",
			"indicator": "Blue",
		},
		{
			"value": total_value,
			"label": _("Total Order Value"),
			"datatype": "Currency",
			"indicator": "Blue",
		},
		{
			"value": total_unpaid,
			"label": _("Total Unpaid Amount"),
			"datatype": "Currency",
			"indicator": "Red",
		},
		{
			"value": total_invoiced_unpaid,
			"label": _("Total Invoiced & Unpaid Amount"),
			"datatype": "Currency",
			"indicator": "Orange",
		},
		{
			"value": total_paid,
			"label": _("Total Paid Amount"),
			"datatype": "Currency",
			"indicator": "Green",
		},
	]
