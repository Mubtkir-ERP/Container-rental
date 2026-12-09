frappe.listview_settings["Container Order"] = {
	onload(listview) {
		// Drivers land on "my assigned orders" — nothing else is relevant to them
		const office = ["System Manager", "Container Manager", "Customer Service", "Driver Supervisor", "Transfer Follow-up"];
		const driver_only = frappe.user.has_role("Driver") && !office.some((r) => frappe.user.has_role(r));
		if (driver_only) {
			frappe.xcall("container_rental.api.get_current_employee").then((employee) => {
				listview.filter_area.clear();
				listview.filter_area.add([["Container Order", "status", "=", "Assigned"]]);
				if (employee) listview.filter_area.add([["Container Order", "assigned_driver", "=", employee]]);
				listview.page.set_title(__("My Assigned Orders"));
			});
			return;
		}

		listview.page.add_action_item(__("Create Sales Invoices"), () => {
			const names = listview.get_checked_items(true);
			if (!names.length) {
				frappe.msgprint(__("Please select at least one order"));
				return;
			}
			frappe.confirm(
				__("Create a separate Sales Invoice for each of the {0} selected orders?", [names.length]),
				() => {
					frappe.call({
						method: "container_rental.container_rental.doctype.container_order.container_order.bulk_make_sales_invoices",
						args: { orders: names },
						freeze: true,
						freeze_message: __("Creating Sales Invoices..."),
						callback(r) {
							if (!r.message) return;
							const { created = [], skipped = [] } = r.message;
							const parts = [];
							if (created.length) {
								const links = created
									.map((c) => `<a href="/app/sales-invoice/${c.invoice}">${c.invoice}</a> (${c.order})`)
									.join("<br>");
								parts.push(`<b>${__("Created {0} invoice(s):", [created.length])}</b><br>${links}`);
							}
							if (skipped.length) {
								const reasons = skipped
									.map((s) => `${s.order}: ${s.reason}`)
									.join("<br>");
								parts.push(`<b>${__("Skipped {0} order(s):", [skipped.length])}</b><br>${reasons}`);
							}
							frappe.msgprint({
								title: __("Bulk Invoice Creation"),
								message: parts.join("<br><br>") || __("No invoices were created"),
								indicator: created.length ? "green" : "orange",
							});
							listview.clear_checked_items();
							listview.refresh();
						},
					});
				}
			);
		});
	},
	add_fields: ["status"],
	get_indicator(doc) {
		const colors = {
			"New": "blue",
			"Awaiting Transfer": "yellow",
			"Awaiting Driver": "orange",
			"Assigned": "purple",
			"Delivered": "green",
			"Cancelled": "gray",
		};
		return [__(doc.status), colors[doc.status] || "gray", "status,=," + doc.status];
	},
};
