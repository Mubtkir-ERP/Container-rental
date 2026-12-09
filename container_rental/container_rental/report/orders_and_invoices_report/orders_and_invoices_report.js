frappe.query_reports["Orders and Invoices Report"] = {
	filters: [
		{
			fieldname: "client",
			label: __("Client Name"),
			fieldtype: "Link",
			options: "Customer",
		},
		{
			fieldname: "from_date",
			label: __("From Date"),
			fieldtype: "Date",
		},
		{
			fieldname: "to_date",
			label: __("To Date"),
			fieldtype: "Date",
		},
		{
			fieldname: "invoice_status",
			label: __("Invoice Status"),
			fieldtype: "Select",
			options: ["", "Not Invoiced", "Draft", "Invoiced"],
			default: "",
		},
		{
			fieldname: "payment_status",
			label: __("Payment Status"),
			fieldtype: "Select",
			options: ["", "Unpaid", "Partly Paid", "Paid"],
			default: "",
		},
	],

	formatter(value, row, column, data, default_formatter) {
		if (column.fieldname === "invoice_status" && data && value) {
			const colors = {
				"Invoiced": "green",
				"Draft": "orange",
				"Not Invoiced": "gray",
			};
			return `<span class="indicator-pill ${colors[value] || "gray"}">${__(value)}</span>`;
		}
		if (column.fieldname === "payment_status" && data && value) {
			const colors = {
				"Paid": "green",
				"Partly Paid": "orange",
				"Unpaid": "red",
			};
			return `<span class="indicator-pill ${colors[value] || "gray"}">${__(value)}</span>`;
		}
		return default_formatter(value, row, column, data);
	},
};
