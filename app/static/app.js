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

// In-app viewer: pages and photos that would open in a new tab (print pages, the job
// summary, photos) open in a panel inside OpenBooks instead. The desktop window would
// otherwise hand them to the web browser. Links to other websites still open outside.
(function () {
    "use strict";
    const IMAGE = /\.(png|jpe?g|gif|webp|bmp|svg)(\?|$)/i;
    let overlay = null;

    function close() {
        if (!overlay) return;
        overlay.remove();
        overlay = null;
        document.body.classList.remove("viewer-open");
    }

    function open(url, title, isImage) {
        close();
        overlay = document.createElement("div");
        overlay.className = "viewer";
        overlay.setAttribute("role", "dialog");
        overlay.setAttribute("aria-modal", "true");
        overlay.innerHTML =
            '<div class="viewer-panel">' +
            '<header class="viewer-bar"><strong class="viewer-title"></strong>' +
            '<div class="viewer-actions">' +
            (isImage ? "" : '<button type="button" class="viewer-print"><span class="icon icon-printer"></span>Print</button>') +
            '<button type="button" class="secondary viewer-close">Close</button></div></header>' +
            '<div class="viewer-body"></div></div>';
        overlay.querySelector(".viewer-title").textContent = title || (isImage ? "Photo" : "Preview");
        const body = overlay.querySelector(".viewer-body");
        let frame = null;
        if (isImage) {
            const img = document.createElement("img");
            img.src = url;
            img.alt = title || "Photo";
            body.appendChild(img);
            body.classList.add("is-image");
        } else {
            frame = document.createElement("iframe");
            frame.src = url;
            frame.title = title || "Preview";
            body.appendChild(frame);
            frame.addEventListener("load", () => {
                try { frame.contentDocument.title && (overlay.querySelector(".viewer-title").textContent = frame.contentDocument.title); } catch (e) { /* other origin */ }
            });
        }
        overlay.addEventListener("click", (e) => {
            if (e.target === overlay || e.target.closest(".viewer-close")) close();
            if (e.target.closest(".viewer-print") && frame) {
                frame.contentWindow.focus();
                frame.contentWindow.print();
            }
        });
        document.body.appendChild(overlay);
        document.body.classList.add("viewer-open");
        overlay.querySelector(".viewer-print, .viewer-close").focus();
    }

    document.addEventListener("keydown", (e) => { if (e.key === "Escape") close(); });

    document.addEventListener("click", (e) => {
        if (e.defaultPrevented || e.button !== 0 || e.ctrlKey || e.metaKey || e.shiftKey) return;
        const link = e.target.closest("a[target=_blank]");
        if (!link || link.hasAttribute("data-external")) return;
        let url;
        try { url = new URL(link.href, location.href); } catch (err) { return; }
        if (url.origin !== location.origin) return; // other websites: let the browser have them
        e.preventDefault();
        const label = (link.getAttribute("aria-label") || link.textContent || "").trim();
        open(url.href, label, IMAGE.test(url.pathname));
    });

    window.OpenBooksViewer = { open, close };
})();
// Forms with data-confirm ask first (e.g. taking a ticket off a job).
document.addEventListener("submit", (e) => {
    const form = e.target.closest("form[data-confirm]");
    if (form && !window.confirm(form.dataset.confirm)) e.preventDefault();
});