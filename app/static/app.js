// OpenBooks page helpers. Everything here is optional sugar: forms still post plain fields.
(function () {
    "use strict";

    const fmt = (n) => "$" + (Math.round(n * 100) / 100).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    const num = (el) => parseFloat(el && el.value) || 0;

    // ---------------------------------------------------------- line items
    function setupLineItems(box) {
        const template = box.querySelector("template[data-line-template]");
        const footer = box.querySelector(".line-footer");
        const subtotal = box.querySelector("[data-line-subtotal]");

        const rows = () => Array.from(box.querySelectorAll("[data-line-row]")).filter((r) => !r.closest("template"));

        function recalc() {
            let total = 0;
            rows().forEach((row) => {
                const amount = num(row.querySelector('[name="item_quantity"]')) * num(row.querySelector('[name="item_unit_price"]'));
                total += amount;
                const cell = row.querySelector("[data-line-amount]");
                if (cell) cell.textContent = fmt(amount);
            });
            if (subtotal) subtotal.textContent = fmt(total);
        }

        function wire(row) {
            row.addEventListener("input", recalc);
            const file = row.querySelector("[data-line-photo]");
            const preview = row.querySelector("[data-line-preview]");
            const camera = row.querySelector(".line-photo .icon-camera");
            const clear = row.querySelector("[data-clear-photo]");
            const hidden = row.querySelector("[data-line-image]");
            file.addEventListener("change", () => {
                if (!file.files.length) return;
                preview.src = URL.createObjectURL(file.files[0]);
                preview.hidden = false;
                camera.hidden = true;
                clear.hidden = false;
                row.querySelector(".line-photo").classList.add("has-photo");
            });
            clear.addEventListener("click", () => {
                file.value = "";
                hidden.value = "";
                preview.hidden = true;
                preview.removeAttribute("src");
                camera.hidden = false;
                clear.hidden = true;
                row.querySelector(".line-photo").classList.remove("has-photo");
            });
            row.querySelector("[data-remove-line]").addEventListener("click", () => {
                if (rows().length > 1) {
                    row.remove();
                } else {
                    row.querySelectorAll("input").forEach((i) => {
                        if (i.type === "file") i.value = "";
                        else if (i.name === "item_quantity") i.value = "1.00";
                        else if (i.name === "item_unit_price") i.value = "0.00";
                        else i.value = "";
                    });
                    clear.click();
                }
                recalc();
            });
        }

        rows().forEach(wire);
        box.querySelector("[data-add-line]").addEventListener("click", () => {
            const row = template.content.firstElementChild.cloneNode(true);
            footer.before(row);
            wire(row);
            row.querySelector('[name="item_description"]').focus();
            recalc();
        });
        // Photo inputs are named by row position just before the form posts.
        box.closest("form").addEventListener("submit", () => {
            rows().forEach((row, index) => {
                row.querySelector("[data-line-photo]").name = "item_photo_" + index;
            });
        });
        recalc();
    }

    // ---------------------------------------------------------- work log form
    function setupWorkForm(form) {
        const rate = form.dataset.laborRate || "0.00";
        const qty = form.querySelector('[name="quantity"]');
        const price = form.querySelector('[name="unit_price"]');
        const qtyLabel = form.querySelector("[data-qty-label]");
        const priceLabel = form.querySelector("[data-price-label]");
        const moneyFields = form.querySelectorAll("[data-money-field]");
        let last = null;

        function sync() {
            const kind = (form.querySelector('[name="kind"]:checked') || {}).value;
            moneyFields.forEach((el) => (el.hidden = kind === "Note"));
            if (kind === "Labor") {
                qtyLabel.textContent = "Hours";
                priceLabel.textContent = "Rate";
                if (last !== "Labor") price.value = rate;
            } else if (kind === "Part") {
                qtyLabel.textContent = "Qty";
                priceLabel.textContent = "Price each";
                if (last === "Labor") { price.value = "0.00"; qty.value = "1"; }
            }
            last = kind;
        }
        form.querySelectorAll('[name="kind"]').forEach((r) => r.addEventListener("change", sync));
        const file = form.querySelector('input[type="file"][name="photo"]');
        const fileName = form.querySelector("[data-file-name]");
        if (file && fileName) file.addEventListener("change", () => (fileName.textContent = file.files.length ? file.files[0].name : "Add photo"));
        sync();
    }

    // ---------------------------------------------------------- start a job
    function setupStartJob() {
        const modes = document.querySelectorAll("[data-customer-mode]");
        if (!modes.length) return;
        const panels = document.querySelectorAll("[data-customer-panel]");
        const syncMode = () => {
            const mode = (document.querySelector("[data-customer-mode]:checked") || {}).value;
            panels.forEach((p) => {
                const on = p.dataset.customerPanel === mode;
                p.hidden = !on;
                p.querySelectorAll("input, select").forEach((i) => (i.disabled = !on));
            });
            const name = document.querySelector('[name="new_customer_name"]');
            if (name) name.required = mode === "new";
        };
        modes.forEach((m) => m.addEventListener("change", syncMode));
        syncMode();

        const toggle = document.querySelector("[data-ticket-toggle]");
        const panel = document.querySelector("[data-ticket-panel]");
        const type = document.querySelector("[data-ticket-type]");
        const syncTicket = () => {
            panel.hidden = !toggle.checked;
            const name = (type.selectedOptions[0] || {}).dataset ? type.selectedOptions[0].dataset.typeName || "" : "";
            panel.querySelectorAll("[data-ticket-kind]").forEach((s) => {
                const kind = s.dataset.ticketKind;
                s.hidden = !((kind === "automotive" && name.includes("auto")) || (kind === "it" && /\bit\b|i\.t\.|tech/.test(name)));
            });
        };
        if (toggle && panel && type) {
            toggle.addEventListener("change", syncTicket);
            type.addEventListener("change", syncTicket);
            syncTicket();
        }
    }

    // ---------------------------------------------------------- build invoice totals
    function setupBuildInvoice(form) {
        const tax = form.querySelector("[data-tax-input]");
        const out = (sel, v) => { const el = form.querySelector(sel); if (el) el.textContent = fmt(v); };
        const recalc = () => {
            let sub = 0;
            form.querySelectorAll('input[type="checkbox"][data-amount]').forEach((c) => {
                if (c.checked) sub += parseFloat(c.dataset.amount) || 0;
                c.closest(".pick-card").classList.toggle("is-picked", c.checked);
            });
            const t = sub * num(tax) / 100;
            out("[data-build-subtotal]", sub);
            out("[data-build-tax]", t);
            out("[data-build-total]", sub + t);
        };
        form.addEventListener("input", recalc);
        form.addEventListener("change", recalc);
        recalc();
    }

    document.addEventListener("DOMContentLoaded", () => {
        document.querySelectorAll("[data-line-items]").forEach(setupLineItems);
        document.querySelectorAll("[data-work-form]").forEach(setupWorkForm);
        document.querySelectorAll("[data-build-invoice]").forEach(setupBuildInvoice);
        setupStartJob();
        // Close an open nav menu when clicking elsewhere.
        document.addEventListener("click", (e) => {
            document.querySelectorAll("details.nav-menu[open]").forEach((menu) => {
                if (!menu.contains(e.target)) menu.removeAttribute("open");
            });
        });
    });
})();
