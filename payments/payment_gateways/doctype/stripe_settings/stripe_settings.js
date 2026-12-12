// Copyright (c) 2017, Frappe Technologies and contributors
// For license information, please see license.txt

frappe.ui.form.on("Stripe Settings", {
	refresh(frm) {
		if (frm.is_new()) return;
		frm.add_custom_button(__("Fetch from Stripe"), () => {
			const dialog = new frappe.ui.Dialog({
				title: __("Fetch from Stripe"),
				fields: [
					{
						fieldtype: "HTML",
						options: `<p class="text-muted">${__(
							"Payouts, fees and payments in these dates are read from Stripe, as the daily check does for the last 30 days."
						)}</p>`,
					},
					{
						fieldname: "from_date",
						fieldtype: "Date",
						label: __("From Date"),
						reqd: 1,
						default: frappe.datetime.add_days(frappe.datetime.get_today(), -30),
					},
					{
						fieldname: "to_date",
						fieldtype: "Date",
						label: __("To Date"),
						reqd: 1,
						default: frappe.datetime.get_today(),
					},
				],
				primary_action_label: __("Fetch"),
				primary_action(values) {
					frappe.call({
						method: "payments.payment_gateways.stripe_reconciliation.fetch_from_stripe",
						args: { gateway: frm.doc.name, ...values },
						callback() {
							dialog.hide();
							frappe.show_alert({
								message: __(
									"Fetching from Stripe. You will be told when it is done."
								),
								indicator: "blue",
							});
						},
					});
				},
			});
			dialog.show();
		});
	},
});
