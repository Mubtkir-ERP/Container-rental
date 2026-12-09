frappe.ui.form.on("Container Order", {
	setup(frm) {
		frm.set_query("container", () => ({
			filters: { size: frm.doc.container_size, status: "Available" },
		}));
		frm.set_query("contract", () => ({
			filters: { client: frm.doc.client, docstatus: 1, contract_status: "Active" },
		}));
		frm.set_query("container", "additional_containers", (doc, cdt, cdn) => {
			const row = locals[cdt][cdn];
			return { filters: { size: row.container_size, status: "Available" } };
		});
	},

	refresh(frm) {
		// The status changes server-side (driver confirm / delivery submit);
		// re-fetch when the cached form is behind so it never shows a stale state.
		if (!frm.is_new() && !frm.is_dirty()) {
			frappe.db.get_value("Container Order", frm.doc.name, "status").then((r) => {
				if (r.message && r.message.status !== frm.doc.status) frm.reload_doc();
			});
		}
		// A supervisor can be a driver too (2-in-1): remember his employee so he
		// can assign an order to himself and confirm its delivery
		frappe.call({ method: "container_rental.container_rental.hr_utils.get_my_driver_employee" })
			.then((r) => {
				frm.my_driver_employee = r.message || null;
				if (frm.my_driver_employee) frm.trigger("render_status_buttons");
			});
		frm.trigger("render_status_buttons");
		frm.trigger("render_location_button");
		frm.trigger("render_driver_view");
		if (frm.doc.assignment_count > 1) {
			// Visible marker that the order was re-assigned after the first driver
			frm.dashboard.set_headline(
				__("This order was reassigned to another driver ({0} assignments) — see the timeline below", [
					frm.doc.assignment_count,
				]),
				"orange"
			);
		}
	},

	render_location_button(frm) {
		if (frm.doc.google_maps_link) {
			frm.add_custom_button(__("Open Location"), () => {
				window.open(frm.doc.google_maps_link, "_blank");
			});
		}
	},

	is_driver_only() {
		const office = ["System Manager", "Container Manager", "Customer Service",
			"Driver Supervisor", "Transfer Follow-up"];
		return frappe.user.has_role("Driver") && !office.some((r) => frappe.user.has_role(r));
	},

	render_driver_view(frm) {
		if (frm.is_new() || !frm.events.is_driver_only()) return;
		// Driver's screen = the "Delivery Info" section only, one action button
		const other_sections = [
			"client_section", "order_section", "additional_section", "rental_section",
			"delivery_schedule_section", "assignment_section", "transfer_section",
			"payment_track_section", "meta_section",
		];
		frm.toggle_display(other_sections, false);
		frm.disable_save();
		if (frm.doc.status === "Assigned") {
			// e.g. a replacement order he cannot deliver right now
			frm.add_custom_button(__("Return to Supervisor"), () => {
				frappe.confirm(__("Return this order to the supervisor to assign another driver?"), () => {
					frappe
						.call({
							method: "run_doc_method",
							args: { dt: frm.doctype, dn: frm.docname, method: "driver_return_to_supervisor" },
						})
						.then(() => {
							frappe.show_alert({ message: __("The order was returned to the supervisor"), indicator: "orange" });
							frappe.set_route("List", "Container Order");
						});
				});
			});
			frm.page.set_primary_action(__("Confirm Delivery"), () => {
				if (!frm.doc.container) {
					frappe.msgprint(__("Enter the container number first"));
					return;
				}
				if (["آجل", "Credit", "D.Note"].includes(frm.doc.payment_method) && !frm.doc.delivery_note_no) {
					frappe.msgprint(__("Enter the delivery note number for credit payment"));
					return;
				}
				// One step: the server stores the container / note and records the delivery
				frappe.call({
					method: "run_doc_method",
					args: {
						dt: frm.doctype, dn: frm.docname, method: "driver_confirm_delivery",
						args: {
							container: frm.doc.container,
							delivery_note_no: frm.doc.delivery_note_no,
							payment_method: frm.doc.payment_method,
						},
					},
					callback() {
						frappe.show_alert({ message: __("Delivery confirmed"), indicator: "green" });
						frm.doc.__unsaved = 0;
						frappe.set_route("List", "Container Order");
					},
				});
			});
		}
	},

	container_size(frm) {
		frm.set_value("container", null);
	},

	rental_days(frm) {
		// days → end date (only when it actually changes, so the two handlers converge)
		if (frm.doc.rental_start_date && frm.doc.rental_days) {
			const end = frappe.datetime.add_days(frm.doc.rental_start_date, frm.doc.rental_days);
			if (end !== frm.doc.rental_end_date) frm.set_value("rental_end_date", end);
		}
	},

	rental_end_date(frm) {
		// end date → days, recomputed on EVERY change of the date
		if (frm.doc.rental_start_date && frm.doc.rental_end_date) {
			const days = frappe.datetime.get_day_diff(frm.doc.rental_end_date, frm.doc.rental_start_date);
			if (days > 0 && days !== frm.doc.rental_days) frm.set_value("rental_days", days);
		}
	},

	rental_start_date(frm) {
		frm.trigger("rental_days");
	},

	client(frm) {
		if (!frm.doc.client || !frappe.model.can_read("Customer")) return;
		// Offer the customer's saved delivery locations as the delivery address
		frappe.db.get_doc("Customer", frm.doc.client).then((customer) => {
			const locations = customer.cr_delivery_locations || [];
			if (!locations.length) return;
			const def = locations.find((a) => a.is_default) || locations[0];
			if (!frm.doc.delivery_address) frm.set_value("delivery_address", def.address);
		});
	},

	suggest_container(frm) {
		if (!frm.doc.container_size) {
			frappe.msgprint(__("Select the container size first"));
			return;
		}
		frappe.call({
			method: "container_rental.container_rental.doctype.container.container.suggest_container",
			args: { size: frm.doc.container_size },
			callback(r) {
				if (r.message) {
					frm.set_value("container", r.message);
				} else {
					frappe.msgprint(__("No available container of this size"));
				}
			},
		});
	},

	render_status_buttons(frm) {
		if (frm.is_new() || frm.events.is_driver_only()) return;
		// Call by dt/dn instead of frm.call: frm.call posts the doc from the
		// browser cache (locals) and, when that lookup comes back empty, the
		// request reaches the server without `docs` and fails with
		// "First non keyword argument must be a string or dict".
		const call = (method, args = {}) =>
			frappe
				.call({
					method: "run_doc_method",
					args: { dt: frm.doctype, dn: frm.docname, method: method, args: args },
				})
				.then(() => frm.reload_doc());

		if (frm.doc.status === "Delivered") {
			frm.remove_custom_button(__("Create Sales Invoice"));
			frappe
				.call({
					method: "run_doc_method",
					args: { dt: frm.doctype, dn: frm.docname, method: "get_sales_invoice" },
				})
				.then((inv_res) => {
					if (inv_res.message) {
						frm.remove_custom_button(__("Create Sales Invoice"));
						return;
					}
					frm.remove_custom_button(__("Create Sales Invoice"));
					frm.add_custom_button(__("Create Sales Invoice"), () => {
						frappe
							.call({
								method: "run_doc_method",
								args: { dt: frm.doctype, dn: frm.docname, method: "make_sales_invoice" },
							})
							.then((r) => {
								if (r.message) {
									frm.remove_custom_button(__("Create Sales Invoice"));
									frappe.set_route("Form", "Sales Invoice", r.message);
								}
							});
					}).addClass("btn-primary");
				});
		}

		if (frm.doc.docstatus === 0 && !frm.is_dirty()) {
			if (frm.doc.status === "New") {
				frm.add_custom_button(__("Confirm Order"), () => call("confirm_order")).addClass("btn-primary");
			}
			if (frm.doc.status === "Awaiting Transfer") {
				frm.add_custom_button(__("Confirm Transfer Receipt"), () => call("confirm_transfer")).addClass("btn-primary");
			}
			const assign_dialog = (title) => {
				const d = new frappe.ui.Dialog({
					title: title,
					fields: [
						{
							fieldname: "driver",
							fieldtype: "Link",
							label: __("Driver"),
							options: "Employee",
							reqd: 1,
							get_query: () => ({ query: "container_rental.container_rental.hr_utils.driver_query" }),
						},
						{
							fieldname: "vehicle",
							fieldtype: "Link",
							label: __("Truck"),
							options: "Truck",
						},
					],
					primary_action_label: __("Assign"),
					primary_action(values) {
						d.hide();
						call("assign_driver", { driver: values.driver, vehicle: values.vehicle });
					},
				});
				d.show();
			};
			if (frm.doc.status === "Awaiting Driver") {
				frm.add_custom_button(__("Assign Driver"), () =>
					assign_dialog(__("Assign Driver to Order"))
				).addClass("btn-primary");
				if (frm.my_driver_employee) {
					frm.add_custom_button(__("Assign to Me"), () =>
						call("assign_driver", { driver: frm.my_driver_employee })
					);
				}
			}
			if (frm.doc.status === "Assigned" && frm.my_driver_employee === frm.doc.assigned_driver) {
				// Office user who is also the assigned driver: same one-step
				// confirmation the driver-only screen offers
				frm.page.set_primary_action(__("Confirm Delivery"), () => {
					const d = new frappe.ui.Dialog({
						title: __("Confirm Delivery"),
						fields: [
							{ fieldname: "container", fieldtype: "Data", label: __("Container No"), reqd: 1,
								default: frm.doc.container },
							{ fieldname: "payment_method", fieldtype: "Link", label: __("Payment Method"),
								options: "Mode of Payment", default: frm.doc.payment_method },
							{ fieldname: "delivery_note_no", fieldtype: "Data", label: __("Delivery Note No"),
								default: frm.doc.delivery_note_no },
						],
						primary_action_label: __("Confirm Delivery"),
						primary_action(values) {
							d.hide();
							call("driver_confirm_delivery", values);
						},
					});
					d.show();
				});
			}
			if (frm.doc.status === "Assigned") {
				// e.g. the first driver's truck broke down on the way
				frm.add_custom_button(__("Reassign Driver"), () =>
					assign_dialog(__("Reassign Order to Another Driver"))
				);
				frm.add_custom_button(__("Record Delivery"), () => {
					frappe.new_doc("Container Delivery", {
						order: frm.doc.name,
						container: frm.doc.container,
						driver: frm.doc.assigned_driver,
						vehicle: frm.doc.assigned_vehicle,
					});
				}).addClass("btn-primary");
			}
			if (["New", "Awaiting Transfer", "Awaiting Driver", "Assigned"].includes(frm.doc.status)) {
				frm.add_custom_button(__("Cancel Order"), () => {
					frappe.confirm(__("Are you sure you want to cancel the order?"), () => call("cancel_order"));
				});
			}
			if (frm.doc.status === "New" || frm.doc.status === "Awaiting Driver") {
				frm.add_custom_button(__("Suggest Container"), () => frm.trigger("suggest_container"));
			}
		}
		if (
			frm.doc.status === "Delivered" &&
			["آجل", "Credit", "D.Note"].includes(frm.doc.payment_method) &&
			!frm.doc.payment_received
		) {
			frm.add_custom_button(__("Record Payment Receipt"), () => {
				const d = new frappe.ui.Dialog({
					title: __("Receive Payment"),
					fields: [
						{ fieldname: "cash_box", fieldtype: "Link", label: __("Cash Account"), options: "Account", get_query: () => ({ filters: { account_type: "Cash", is_group: 0 } }) },
					],
					primary_action_label: __("Record"),
					primary_action(values) {
						d.hide();
						call("mark_payment_received", { cash_box: values.cash_box });
					},
				});
				d.show();
			}).addClass("btn-primary");
		}
	},
});
