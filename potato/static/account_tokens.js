/* API tokens page (/account/tokens): create, list and revoke the signed-in
 * user's personal tokens. The plaintext is shown once, after creation. */
(function () {
    "use strict";
    var PREFIX = (window.PotatoTokens || {}).prefix || "";
    var API = PREFIX + "/api/tokens";

    function $(id) { return document.getElementById(id); }
    function el(tag, cls, text) {
        var n = document.createElement(tag);
        if (cls) { n.className = cls; }
        if (text !== undefined && text !== null) { n.textContent = String(text); }
        return n;
    }
    function toast(msg) {
        var t = $("cbs-toast");
        t.textContent = msg;
        t.hidden = false;
        clearTimeout(toast._t);
        toast._t = setTimeout(function () { t.hidden = true; }, 4000);
    }
    function when(ts) {
        return ts ? new Date(ts * 1000).toLocaleString() : "never";
    }
    function call(method, url, body) {
        return fetch(url, {
            method: method, credentials: "same-origin",
            headers: body ? {"Content-Type": "application/json"} : {},
            body: body ? JSON.stringify(body) : undefined,
        }).then(function (r) {
            return r.json().catch(function () { return {}; }).then(function (d) {
                if (!r.ok) { throw new Error(d.error || ("HTTP " + r.status)); }
                return d;
            });
        });
    }

    function render(tokens) {
        var body = $("tok-table").querySelector("tbody");
        body.textContent = "";
        if (!tokens.length) {
            var tr = el("tr");
            var td = el("td", null, "No tokens yet.");
            td.colSpan = 6;
            tr.appendChild(td);
            body.appendChild(tr);
            return;
        }
        tokens.forEach(function (t) {
            var tr = el("tr");
            var th = el("th", null, t.name);
            th.scope = "row";
            tr.appendChild(th);
            tr.appendChild(el("td", null, "…" + t.hint));
            tr.appendChild(el("td", null, t.read_only ? "read-only" : "read and write"));
            tr.appendChild(el("td", null, t.revoked ? "revoked" : (t.expired ? "expired" : when(t.expires_at))));
            tr.appendChild(el("td", null, when(t.last_used_at)));
            var cell = el("td");
            if (!t.revoked && !t.expired) {
                var b = el("button", "cbs-go", "Revoke");
                b.type = "button";
                b.setAttribute("aria-label", "Revoke " + t.name);
                b.addEventListener("click", function () {
                    call("DELETE", API + "/" + encodeURIComponent(t.id)).then(function () {
                        toast("Revoked " + t.name + ".");
                        load();
                    }).catch(function (e) { toast(e.message); });
                });
                cell.appendChild(b);
            }
            tr.appendChild(cell);
            body.appendChild(tr);
        });
    }

    function load() {
        call("GET", API).then(function (d) { render(d.tokens || []); })
            .catch(function (e) { toast(e.message); });
    }

    $("tok-form").addEventListener("submit", function (e) {
        e.preventDefault();
        call("POST", API, {
            name: $("tok-name").value, days: parseInt($("tok-days").value, 10),
            read_only: $("tok-ro").checked,
        }).then(function (d) {
            $("tok-value").textContent = d.token;
            $("tok-new").hidden = false;
            $("tok-name").value = "";
            $("tok-copy").focus();
            load();
        }).catch(function (err) { toast(err.message); });
    });
    $("tok-copy").addEventListener("click", function () {
        var text = $("tok-value").textContent;
        if (navigator.clipboard) {
            navigator.clipboard.writeText(text).then(function () { toast("Copied."); },
                function () { toast("Select the token and copy it."); });
        } else {
            toast("Select the token and copy it.");
        }
    });
    load();
}());
