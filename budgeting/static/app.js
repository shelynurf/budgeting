/* Budget app: small progressive enhancements. No external libraries. */
(function () {
  "use strict";

  // ------------------------------------------------------------ money (mirror of money.py, for live totals only;
  // the server re-validates everything)
  function numberCents(s) {
    if (!s || !/^[0-9.,]+$/.test(s)) return null;
    var dot = s.lastIndexOf("."), comma = s.lastIndexOf(","), intPart, frac = "";
    if (dot >= 0 && comma >= 0) {
      var dec = dot > comma ? "." : ",";
      var i = s.lastIndexOf(dec);
      intPart = s.slice(0, i).split(dec === "." ? "," : ".").join("");
      frac = s.slice(i + 1);
    } else if (dot >= 0 || comma >= 0) {
      var sep = dot >= 0 ? "." : ",";
      var parts = s.split(sep);
      if (parts.length > 2 || parts[parts.length - 1].length === 3) intPart = parts.join("");
      else { intPart = parts[0]; frac = parts[1]; }
    } else intPart = s;
    if (!/^\d*$/.test(intPart) || frac.length > 2 || !/^\d*$/.test(frac)) return null;
    return parseInt(intPart || "0", 10) * 100 + parseInt((frac + "00").slice(0, 2), 10);
  }

  function isExpression(text) {
    var s = String(text == null ? "" : text).replace(/rp\.?/gi, "").replace(/\s/g, "");
    return /[*/()]/.test(s) || /[0-9.,][-+]/.test(s);
  }

  // Amount or calculation ("502325-100000") -> cents, or null if invalid. Mirrors money.parse_amount.
  function parseAmount(text) {
    var s = String(text == null ? "" : text).trim().replace(/−/g, "-").replace(/rp\.?/gi, "").replace(/\s/g, "");
    if (!s) return null;
    if (!isExpression(s)) {
      var neg = s[0] === "-";
      if (s[0] === "-" || s[0] === "+") s = s.slice(1);
      var v = numberCents(s);
      return v === null ? null : (neg ? -v : v);
    }
    var tokens = s.match(/[0-9][0-9.,]*|[-+*/()]|./g) || [], pos = 0, ok = true;
    function peek() { return tokens[pos]; }
    function expr() {
      var v = term();
      while (peek() === "+" || peek() === "-") { v = tokens[pos++] === "+" ? v + term() : v - term(); }
      return v;
    }
    function term() {
      var v = factor();
      while (peek() === "*" || peek() === "/") {
        var op = tokens[pos++], r = factor();
        if (op === "*") v = v * r; else if (r === 0) { ok = false; return 0; } else v = v / r;
      }
      return v;
    }
    function factor() {
      var t = peek();
      if (t === "+" || t === "-") { pos++; var f = factor(); return t === "-" ? -f : f; }
      if (t === "(") { pos++; var v = expr(); if (peek() === ")") { pos++; return v; } ok = false; return 0; }
      if (t && /^[0-9]/.test(t)) { pos++; var c = numberCents(t); if (c === null) { ok = false; return 0; } return c / 100; }
      ok = false; return 0;
    }
    var value = expr();
    if (!ok || pos !== tokens.length || !isFinite(value)) return null;
    var cents = value * 100;
    return Math.sign(cents) * Math.floor(Math.abs(cents) + 0.5 + 1e-9);
  }

  // Live "= Rp ..." preview under any amount input when a calculation is typed.
  document.addEventListener("input", function (ev) {
    var input = ev.target;
    if (!input.matches || !input.matches('input[inputmode="decimal"]')) return;
    var preview = input.nextElementSibling && input.nextElementSibling.classList.contains("calc-preview")
      ? input.nextElementSibling : null;
    if (!isExpression(input.value)) { if (preview) preview.remove(); return; }
    if (!preview) {
      preview = document.createElement("div");
      preview.className = "calc-preview";
      preview.setAttribute("aria-live", "polite");
      input.insertAdjacentElement("afterend", preview);
    }
    var v = parseAmount(input.value);
    preview.textContent = v === null ? "Invalid calculation" : "= " + formatIdr(v);
    preview.classList.toggle("bad", v === null || v <= 0);
  });

  function formatIdr(cents) {
    var neg = cents < 0, abs = Math.abs(cents);
    var whole = Math.floor(abs / 100), frac = abs % 100;
    var text = "Rp " + whole.toString().replace(/\B(?=(\d{3})+(?!\d))/g, ",");
    if (frac) text += "." + (frac < 10 ? "0" : "") + frac;
    return (neg ? "-" : "") + text;
  }

  function el(tag, attrs, children) {
    var e = document.createElement(tag);
    for (var k in attrs || {}) {
      if (k === "class") e.className = attrs[k];
      else if (k === "text") e.textContent = attrs[k];
      else if (k.slice(0, 2) === "on") e.addEventListener(k.slice(2), attrs[k]);
      else if (attrs[k] === true) e.setAttribute(k, "");
      else if (attrs[k] !== false && attrs[k] != null) e.setAttribute(k, attrs[k]);
    }
    (children || []).forEach(function (c) { if (c != null) e.appendChild(typeof c === "string" ? document.createTextNode(c) : c); });
    return e;
  }


  // ------------------------------------------------------------ searchable category picker (combobox)
  // Enhances <select data-combobox>: the native select stays in the form (and keeps its change
  // listeners); a text box filters options by their full path, so typing "food" finds Cooking
  // under Food. Options show only the category's own name, indented by level; the parent is
  // shown in small text when two categories share a name, and while searching.
  var comboCount = 0;
  function enhanceCombos(scope) {
    (scope || document).querySelectorAll("select[data-combobox]").forEach(enhanceCombo);
  }
  window.enhanceCombos = enhanceCombos;

  function unwrapCombos(node) {
    node.querySelectorAll(".combo").forEach(function (wrap) {
      var sel = wrap.querySelector("select");
      sel.removeAttribute("data-enhanced");
      sel.classList.remove("combo-native");
      wrap.parentNode.replaceChild(sel, wrap);
    });
  }
  window.unwrapCombos = unwrapCombos;

  function optionInfo(opt) {
    var group = opt.parentElement && opt.parentElement.tagName === "OPTGROUP" ? opt.parentElement : null;
    var label = opt.getAttribute("data-label") || opt.textContent.trim();
    return {
      opt: opt, value: opt.value, label: label,
      path: opt.getAttribute("data-path") || label,
      depth: parseInt(opt.getAttribute("data-depth") || "0", 10),
      note: opt.getAttribute("data-note") || "",
      group: group, usable: !opt.disabled && !opt.hidden && !(group && (group.disabled || group.hidden))
    };
  }

  function enhanceCombo(select) {
    if (select.hasAttribute("data-enhanced")) return;
    select.setAttribute("data-enhanced", "");
    var id = "combo-" + (++comboCount);
    var wrap = document.createElement("div");
    wrap.className = "combo";
    select.parentNode.insertBefore(wrap, select);
    wrap.appendChild(select);
    select.classList.add("combo-native");
    select.tabIndex = -1;
    var input = el("input", {
      type: "text", class: "combo-input" + (select.className.indexOf("uncertain") >= 0 ? " uncertain" : ""),
      role: "combobox", "aria-expanded": "false", "aria-controls": id, "aria-autocomplete": "list",
      autocomplete: "off", spellcheck: "false", placeholder: "Type to search…",
      "aria-label": select.getAttribute("aria-label") || "Category", title: select.title || null
    });
    var list = el("ul", { class: "combo-list", role: "listbox", id: id, hidden: true });
    wrap.appendChild(input);
    wrap.appendChild(list);
    var items = [], active = -1, open = false;

    function selectedInfo() {
      var opt = select.options[select.selectedIndex];
      return opt ? optionInfo(opt) : null;
    }
    function showSelected() {
      var info = selectedInfo();
      input.value = info ? info.label : "";
      input.title = info && info.value !== "" ? info.path : (select.title || "");
      input.disabled = select.disabled;
      input.classList.toggle("uncertain", select.classList.contains("uncertain"));
    }
    function build(query) {
      var all = [].map.call(select.querySelectorAll("option"), optionInfo).filter(function (o) { return o.usable; });
      var names = {};
      all.forEach(function (o) { var k = o.label.toLowerCase(); names[k] = (names[k] || 0) + 1; });
      var tokens = (query || "").toLowerCase().split(/\s+/).filter(Boolean);
      var matches = all.filter(function (o) {
        var hay = (o.path + " " + o.note).toLowerCase();
        return tokens.every(function (t) { return hay.indexOf(t) >= 0; });
      });
      list.innerHTML = "";
      items = [];
      var lastGroup = null, groups = new Set(all.map(function (o) { return o.group; }));
      matches.forEach(function (o) {
        if (o.group && o.group !== lastGroup && groups.size > 1) {
          list.appendChild(el("li", { class: "combo-group", role: "presentation" }, [o.group.label]));
        }
        lastGroup = o.group;
        var parent = o.path.lastIndexOf(" › ") > 0 ? o.path.slice(0, o.path.lastIndexOf(" › ")) : "";
        var showParent = parent && (tokens.length || names[o.label.toLowerCase()] > 1);
        var li = el("li", {
          class: "combo-option" + (o.value === select.value ? " selected" : ""), role: "option",
          id: id + "-" + items.length, "aria-selected": o.value === select.value ? "true" : "false",
          title: o.path, style: tokens.length ? null : "padding-left:" + (10 + o.depth * 16) + "px"
        }, [el("span", {}, [o.value === "" ? "—" : o.label]),
            showParent ? el("span", { class: "combo-parent" }, [parent]) : null,
            o.note ? el("span", { class: "combo-parent" }, [o.note]) : null]);
        var index = items.length;
        li.addEventListener("mousedown", function (ev) { ev.preventDefault(); choose(index); });
        items.push({ li: li, info: o });
        list.appendChild(li);
      });
      if (!items.length) list.appendChild(el("li", { class: "combo-empty" }, ["No matching category"]));
      active = Math.max(0, items.findIndex(function (it) { return it.info.value === select.value; }));
      if (tokens.length) active = 0;
      highlight();
    }
    function highlight() {
      items.forEach(function (it, i) { it.li.classList.toggle("active", i === active); });
      if (items[active]) {
        input.setAttribute("aria-activedescendant", items[active].li.id);
        items[active].li.scrollIntoView({ block: "nearest" });
      } else input.removeAttribute("aria-activedescendant");
    }
    function openList(query) {
      if (select.disabled) return;
      build(query);
      list.hidden = false; open = true;
      input.setAttribute("aria-expanded", "true");
    }
    function closeList() {
      list.hidden = true; open = false;
      input.setAttribute("aria-expanded", "false");
      showSelected();
    }
    function choose(i) {
      var it = items[i];
      if (!it) return;
      select.value = it.info.value;
      select.dispatchEvent(new Event("change", { bubbles: true }));
      closeList();
    }
    input.addEventListener("focus", function () { input.select(); openList(""); });
    input.addEventListener("click", function () { if (!open) openList(""); });
    input.addEventListener("input", function () { openList(input.value); });
    input.addEventListener("blur", function () { setTimeout(closeList, 120); });
    input.addEventListener("keydown", function (ev) {
      if (ev.key === "ArrowDown" || ev.key === "ArrowUp") {
        ev.preventDefault();
        if (!open) { openList(""); return; }
        active = Math.min(items.length - 1, Math.max(0, active + (ev.key === "ArrowDown" ? 1 : -1)));
        highlight();
      } else if (ev.key === "Enter") {
        if (open) { ev.preventDefault(); choose(active); }
      } else if (ev.key === "Escape") {
        if (open) { ev.preventDefault(); closeList(); }
      } else if (ev.key === "Tab") {
        if (open && input.value && items[active] && input.value !== (selectedInfo() || {}).label) choose(active);
      }
    });
    select.addEventListener("change", showSelected);
    showSelected();
  }

  // ------------------------------------------------------------ confirm dialogs on destructive forms
  document.addEventListener("submit", function (ev) {
    var msg = ev.target.getAttribute("data-confirm");
    if (msg && !window.confirm(msg)) ev.preventDefault();
  });

  // ------------------------------------------------------------ type radio → filter category options
  document.querySelectorAll("[data-tx-form]").forEach(function (form) {
    var select = form.querySelector("[data-category-select]");
    function sync() {
      var checked = form.querySelector("input[name=type]:checked");
      if (!select || !checked) return;
      var type = checked.value;
      select.querySelectorAll("optgroup").forEach(function (g) {
        var on = g.getAttribute("data-type") === type;
        g.hidden = !on; g.disabled = !on;
      });
      var cur = select.options[select.selectedIndex];
      if (!cur || cur.getAttribute("data-type") !== type) {
        var first = select.querySelector('option[data-type="' + type + '"]');
        if (first) select.value = first.value;
      }
      select.dispatchEvent(new Event("change", { bubbles: true }));
    }
    form.querySelectorAll("input[name=type]").forEach(function (r) { r.addEventListener("change", sync); });
    sync();
  });

  // ------------------------------------------------------------ credit card plan (010): show fields + preview
  var MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  var PERIOD_MONTHS = [];
  try { var pmEl = document.getElementById("period-months"); if (pmEl) PERIOD_MONTHS = JSON.parse(pmEl.textContent) || []; } catch (e) { PERIOD_MONTHS = []; }
  document.querySelectorAll("[data-tx-form]").forEach(function (form) {
    var box = form.querySelector("[data-card-plan]");
    if (!box) return;
    var pay = form.querySelector("select[name=payment]");
    var billing = box.querySelector("[name=card_billing]");
    var count = box.querySelector("[name=card_installments]");
    var amount = form.querySelector("input[name=amount]");
    var day = form.querySelector("input[name=date]");
    var out = box.querySelector("[data-card-preview]");
    function update() {
      var type = form.querySelector("input[name=type]:checked");
      var on = pay && pay.value === "card" && (!type || type.value === "expense");
      box.hidden = !on;
      if (!on || !out) return;
      var n = parseInt(count.value, 10) || 1, cents = parseAmount(amount ? amount.value : "");
      var iso = day && day.value ? day.value : new Date().toISOString().slice(0, 10);
      var d = new Date(iso + "T00:00:00"), m = d.getMonth(), y = d.getFullYear();
      // 029: a purchase belongs to the month of its period (the month the period ends in).
      PERIOD_MONTHS.forEach(function (p) {
        if (p[2] && iso >= p[0] && (!p[1] || iso <= p[1])) {
          var parts = p[2].split(" "); m = MONTHS.indexOf(parts[0]); y = parseInt(parts[1], 10);
        }
      });
      if (billing.value === "next") m += 1;
      y += Math.floor(m / 12);
      var when = MONTHS[m % 12] + " " + y;
      if (cents === null || cents <= 0 || n < 1 || n > 36) { out.textContent = ""; return; }
      var base = Math.floor(cents / (n * 100)) * 100;
      if (n > 1 && base <= 0) { out.textContent = "Each part must be at least Rp 1."; return; }
      out.textContent = n === 1 ? (billing.value === "next" ? "Next month: " : "Same month as the purchase: ") + when + " period"
        : n + " \u00d7 " + formatIdr(base) + (cents - base * n ? " (first " + formatIdr(cents - base * (n - 1)) + ")" : "")
          + " from about " + when;
    }
    [pay, billing, count, amount, day].forEach(function (el) { if (el) { el.addEventListener("input", update); el.addEventListener("change", update); } });
    form.querySelectorAll("input[name=type]").forEach(function (r) { r.addEventListener("change", update); });
    update();
  });

  // ------------------------------------------------------------ split screen
  document.querySelectorAll("[data-split-form]").forEach(function (form) {
    var total = parseInt(form.getAttribute("data-total"), 10);
    var list = form.querySelector("[data-parts]");
    var out = form.querySelector("[data-remaining]");
    var submit = form.querySelector("[data-split-submit]");
    function update() {
      var sum = 0, bad = false;
      list.querySelectorAll("input[name=part_amount]").forEach(function (i) {
        var v = parseAmount(i.value);
        if (v === null || v <= 0) bad = true; else sum += v;
        i.classList.toggle("invalid", i.value !== "" && (v === null || v <= 0));
      });
      var left = total - sum;
      out.textContent = left === 0 ? "✓ Parts add up to " + formatIdr(total)
        : (left > 0 ? formatIdr(left) + " left to allocate" : formatIdr(-left) + " too much");
      out.className = "split-remaining " + (left === 0 && !bad ? "ok" : "bad");
      submit.disabled = left !== 0 || bad || list.children.length < 2;
      list.querySelectorAll("[data-remove-part]").forEach(function (b) { b.disabled = list.children.length <= 2; });
    }
    form.querySelector("[data-add-part]").addEventListener("click", function () {
      var clone = list.lastElementChild.cloneNode(true);
      unwrapCombos(clone);
      clone.querySelectorAll("input").forEach(function (i) { i.value = ""; i.classList.remove("invalid"); });
      clone.querySelectorAll("[data-part-share]").forEach(function (sel) { sel.value = ""; });
      list.appendChild(clone);
      syncRepay(clone);
      enhanceCombos(clone);
      update();
    });
    list.addEventListener("click", function (ev) {
      if (ev.target.matches("[data-remove-part]") && list.children.length > 2) {
        ev.target.closest("[data-part]").remove();
        update();
      }
    });
    list.addEventListener("input", update);
    // 019: a part picked as a repayment shows "From" and dims its category (it becomes "Repaid by friends").
    function syncRepay(part) {
      var sel = part.querySelector("[data-part-share]");
      if (!sel) return;
      var on = !!sel.value;
      part.classList.toggle("is-repayment", on);
      var from = part.querySelector("[data-part-from]");
      if (from) from.hidden = !on;
    }
    list.querySelectorAll("[data-part]").forEach(syncRepay);
    list.addEventListener("change", function (ev) {
      if (ev.target.matches("[data-part-share]")) syncRepay(ev.target.closest("[data-part]"));
    });
    // Pre-fill the second part with the remainder when the first is edited.
    list.addEventListener("change", function (ev) {
      var amounts = list.querySelectorAll("input[name=part_amount]");
      if (ev.target === amounts[0] && amounts.length === 2 && !amounts[1].value) {
        var v = parseAmount(amounts[0].value);
        if (v !== null && v < total) amounts[1].value = toInput(total - v);
        update();
      }
    });
    update();
  });

  function toInput(cents) {
    var whole = Math.floor(cents / 100), frac = cents % 100;
    return frac ? whole + "." + (frac < 10 ? "0" : "") + frac : String(whole);
  }

  // ------------------------------------------------------------ donut: link slices and legend rows on hover
  document.querySelectorAll(".donut-wrap").forEach(function (wrap) {
    function set(i) {
      wrap.classList.toggle("hovering", i !== null);
      wrap.querySelectorAll("[data-slice]").forEach(function (n) {
        n.classList.toggle("hot", n.getAttribute("data-slice") === i);
      });
    }
    wrap.querySelectorAll("[data-slice]").forEach(function (n) {
      n.addEventListener("mouseenter", function () { set(n.getAttribute("data-slice")); });
      n.addEventListener("mouseleave", function () { set(null); });
    });
  });

  // ------------------------------------------------------------ share with friends (018: my share + one friends' share)
  document.querySelectorAll("[data-share-form]").forEach(function (form) {
    var total = parseInt(form.getAttribute("data-total"), 10);
    var out = form.querySelector("[data-share-remaining]");
    var mine = form.querySelector("[data-share-mine]");
    var friends = form.querySelector("[data-share-friends]");
    var auto = form.querySelector("[data-share-auto]");
    var shown = form.querySelector("[data-share-friends-out]");
    var edited = form.querySelector("[data-share-edited]");
    function centsToInput(c) { return (c % 100 ? (c / 100).toFixed(2) : String(c / 100)); }
    function update() {
      var m = mine.value.trim() ? parseAmount(mine.value) : 0;
      var badMine = m === null || m < 0;
      mine.classList.toggle("invalid", badMine);
      var isEdited = edited.value === "1";
      if (!isEdited) {
        var rest = badMine ? 0 : Math.max(total - m, 0);
        friends.value = centsToInput(rest);
        shown.textContent = formatIdr(rest);
      }
      var f = friends.value.trim() ? parseAmount(friends.value) : 0;
      var ok = false, msg;
      if (badMine) msg = "Enter a valid amount for your share.";
      else if (m > total) msg = "Your share can’t be more than the total (" + formatIdr(total) + ").";
      else if (f === null || f < 0) msg = "Enter a valid amount for the friends' share.";
      else if (f === 0) msg = "Nothing left for friends: your share is the whole amount.";
      else if (m + f !== total) msg = "Shares add up to " + formatIdr(m + f) + ", the total is " + formatIdr(total) + ".";
      else { ok = true; msg = "✓ " + formatIdr(m) + " + " + formatIdr(f) + " = " + formatIdr(total); }
      out.textContent = msg;
      out.className = "split-remaining " + (ok ? "ok" : "bad");
    }
    form.querySelector("[data-share-edit]").addEventListener("click", function () {
      edited.value = "1"; auto.hidden = true; friends.hidden = false; friends.focus(); friends.select();
    });
    form.addEventListener("input", update);
    update();
  });

  // ------------------------------------------------------------ collapsible category trees
  // Tables with data-tree-start-collapsed open with only top-level rows; with data-tree-key the
  // user's choices are remembered in this browser (best effort: storage may be unavailable).
  function loadState(key) {
    try { var v = window.localStorage.getItem("tree:" + key); return v ? JSON.parse(v) : null; } catch (e) { return null; }
  }
  function saveState(key, state) {
    try { window.localStorage.setItem("tree:" + key, JSON.stringify(state)); } catch (e) { /* ignore */ }
  }
  document.querySelectorAll("[data-tree]").forEach(function (table) {
    var key = table.getAttribute("data-tree-key");
    var parents = [].map.call(table.querySelectorAll("[data-tree-toggle]"), function (b) { return b.getAttribute("data-tree-toggle"); });
    var collapsed = {};
    var saved = key ? loadState(key) : null;
    parents.forEach(function (id) {
      collapsed[id] = saved && id in saved ? saved[id] : table.hasAttribute("data-tree-start-collapsed");
    });
    function apply() {
      table.querySelectorAll("[data-tree-node]").forEach(function (row) {
        var id = row.getAttribute("data-tree-node");
        var anc = row.getAttribute("data-tree-ancestors").trim().split(/\s+/).filter(Boolean);
        row.hidden = anc.some(function (a) { return collapsed[a]; });
        row.classList.toggle("is-collapsed", !!collapsed[id]);
      });
      table.querySelectorAll("[data-tree-toggle]").forEach(function (btn) {
        var c = !!collapsed[btn.getAttribute("data-tree-toggle")];
        btn.setAttribute("aria-expanded", c ? "false" : "true");
        btn.textContent = c ? "▸" : "▾";
      });
      if (key) saveState(key, collapsed);
    }
    table.addEventListener("click", function (ev) {
      var btn = ev.target.closest("[data-tree-toggle]");
      if (!btn) return;
      var id = btn.getAttribute("data-tree-toggle");
      collapsed[id] = !collapsed[id];
      apply();
    });
    document.querySelectorAll('[data-tree-all][data-tree-target="' + table.id + '"]').forEach(function (b) {
      b.addEventListener("click", function () {
        var c = b.getAttribute("data-tree-all") === "collapse";
        parents.forEach(function (id) { collapsed[id] = c; });
        apply();
      });
    });
    apply();
  });

  // ------------------------------------------------------------ add category: a subcategory takes its parent's type
  document.querySelectorAll("[data-add-category]").forEach(function (form) {
    var parent = form.querySelector("select[name=parent_id]");
    var type = form.querySelector("select[name=type]");
    function sync() {
      var opt = parent.options[parent.selectedIndex];
      var t = opt && opt.getAttribute("data-type");
      if (t) type.value = t;
      type.disabled = !!t;
    }
    parent.addEventListener("change", sync);
    form.addEventListener("submit", function () { type.disabled = false; });
    sync();
  });

  // ------------------------------------------------------------ rules editor (General + origin groups)
  document.querySelectorAll("[data-rules-form]").forEach(function (form) {
    var groupsBox = form.querySelector("[data-rule-groups]");
    var rowTpl = form.querySelector("[data-rule-template]");
    var groupTpl = form.querySelector("[data-group-template]");
    function syncRow(row) {
      var action = row.querySelector("[data-rule-action]");
      var cat = row.querySelector("[data-rule-category]");
      cat.disabled = action.value === "ignore";
      cat.required = action.value !== "ignore";
      cat.dispatchEvent(new Event("change", { bubbles: true }));
    }
    form.classList.add("rules-js");
    var dirty = form.querySelector("[data-rules-dirty]");
    function markDirty() { if (dirty) dirty.hidden = false; }
    function optText(sel) { var o = sel.selectedOptions[0]; return o ? (o.getAttribute("data-path") || o.textContent.trim()) : ""; }
    function refreshView(row) {
      var kw = row.querySelector("input[name=keyword]").value.trim();
      row.querySelector('[data-v="keyword"]').textContent = kw;
      var action = row.querySelector("[data-rule-action]");
      var av = row.querySelector('[data-v="action"]');
      av.textContent = "";
      if (action.value === "category") av.textContent = "Set category";
      else {
        var b = document.createElement("span");
        b.className = "badge " + (action.value === "ignore" ? "badge-muted" : "badge-card");
        b.textContent = optText(action);
        av.appendChild(b);
      }
      var cat = row.querySelector("[data-rule-category]");
      row.querySelector('[data-v="category"]').textContent = action.value === "ignore" ? "-" : (optText(cat) || "-");
      row.querySelector('[data-v="type"]').textContent = optText(row.querySelector("select[name=type]"));
    }
    function addRow(section) {
      var row = rowTpl.content.firstElementChild.cloneNode(true);
      row.querySelector("[data-rule-group]").value = section.getAttribute("data-origin");
      section.querySelector("[data-rules]").appendChild(row);
      syncRow(row);
      enhanceCombos(row);
      showGroup(section.getAttribute("data-origin"));
      row.querySelector("input[name=keyword]").focus();
      markDirty();
    }
    // Chips show one group at a time (General first). Without JS every group is listed.
    var chips = form.querySelector("[data-rule-chips]");
    var addGroupBox = form.querySelector("[data-add-group-box]");
    var current = "";
    function showGroup(origin) {
      current = origin;
      groupsBox.querySelectorAll("[data-rule-group-section]").forEach(function (sec) {
        sec.hidden = sec.getAttribute("data-origin").toLowerCase() !== origin.toLowerCase();
      });
      chips.querySelectorAll("[data-show-group]").forEach(function (c) {
        c.classList.toggle("on", c.getAttribute("data-show-group").toLowerCase() === origin.toLowerCase());
      });
    }
    function addChip(origin) {
      var c = document.createElement("button");
      c.type = "button"; c.className = "chip"; c.setAttribute("data-show-group", origin); c.textContent = origin;
      chips.insertBefore(c, chips.querySelector("[data-show-add-group]"));
    }
    if (chips) {
      chips.hidden = false;
      if (addGroupBox) addGroupBox.hidden = true;
      showGroup("");
      chips.addEventListener("click", function (ev) {
        var c = ev.target.closest("[data-show-group]");
        if (c) { showGroup(c.getAttribute("data-show-group")); return; }
        if (ev.target.closest("[data-show-add-group]") && addGroupBox) {
          addGroupBox.hidden = !addGroupBox.hidden;
          if (!addGroupBox.hidden) addGroupBox.querySelector("input").focus();
        }
      });
    }
    var addCurrent = form.querySelector("[data-add-rule-current]");
    if (addCurrent) addCurrent.addEventListener("click", function () {
      var sec = [].find.call(groupsBox.querySelectorAll("[data-rule-group-section]"), function (x) {
        return x.getAttribute("data-origin").toLowerCase() === current.toLowerCase();
      }) || groupsBox.querySelector("[data-rule-group-section]");
      if (sec) addRow(sec);
    });
    form.querySelectorAll("[data-rule]").forEach(syncRow);
    form.addEventListener("click", function (ev) {
      var addBtn = ev.target.closest("[data-add-rule]");
      if (addBtn) { addRow(addBtn.closest("[data-rule-group-section]")); return; }
      var row = ev.target.closest("[data-rule]");
      if (!row) return;
      var body = row.parentElement;
      var menu = ev.target.closest("details.kebab");
      if (ev.target.closest("[data-remove-rule]")) { row.remove(); markDirty(); return; }
      if (ev.target.closest("[data-edit-rule]")) {
        row.classList.add("is-editing");
        if (menu) menu.removeAttribute("open");
        row.querySelector("input[name=keyword]").focus();
        return;
      }
      if (ev.target.closest("[data-done-rule]")) {
        var kw = row.querySelector("input[name=keyword]");
        if (!kw.value.trim()) { kw.reportValidity(); return; }
        refreshView(row); row.classList.remove("is-editing"); return;
      }
      var mv = ev.target.closest("[data-move]");
      var move = mv && mv.getAttribute("data-move");
      if (move === "-1" && row.previousElementSibling) { body.insertBefore(row, row.previousElementSibling); markDirty(); }
      if (move === "1" && row.nextElementSibling) { body.insertBefore(row.nextElementSibling, row); markDirty(); }
      if (move && menu) menu.removeAttribute("open");
    });
    // Drag a rule by its grip to reorder it within its group (mouse, pen and touch).
    var drag = null;
    form.addEventListener("pointerdown", function (ev) {
      var grip = ev.target.closest("[data-drag-rule]");
      if (!grip || ev.button > 0) return;
      ev.preventDefault();
      var row = grip.closest("[data-rule]");
      drag = { row: row, body: row.parentElement, id: ev.pointerId, moved: false };
      grip.setPointerCapture(ev.pointerId);
      row.classList.add("rule-dragging");
    });
    form.addEventListener("pointermove", function (ev) {
      if (!drag || ev.pointerId !== drag.id) return;
      var y = ev.clientY, row = drag.row, body = drag.body;
      var prev = row.previousElementSibling, next = row.nextElementSibling;
      if (prev && y < prev.getBoundingClientRect().top + prev.offsetHeight / 2) { body.insertBefore(row, prev); drag.moved = true; }
      else if (next && y > next.getBoundingClientRect().top + next.offsetHeight / 2) { body.insertBefore(next, row); drag.moved = true; }
      var edge = 60;
      if (y < edge) window.scrollBy(0, -8); else if (y > window.innerHeight - edge) window.scrollBy(0, 8);
    });
    function endDrag(ev) {
      if (!drag || ev.pointerId !== drag.id) return;
      drag.row.classList.remove("rule-dragging");
      if (drag.moved) markDirty();
      drag = null;
    }
    form.addEventListener("pointerup", endDrag);
    form.addEventListener("pointercancel", endDrag);
    form.addEventListener("keydown", function (ev) {
      var grip = ev.target.closest("[data-drag-rule]");
      if (!grip || (ev.key !== "ArrowUp" && ev.key !== "ArrowDown")) return;
      ev.preventDefault();
      var row = grip.closest("[data-rule]"), body = row.parentElement;
      if (ev.key === "ArrowUp" && row.previousElementSibling) body.insertBefore(row, row.previousElementSibling);
      else if (ev.key === "ArrowDown" && row.nextElementSibling) body.insertBefore(row.nextElementSibling, row);
      else return;
      grip.focus(); markDirty();
    });
    form.addEventListener("change", function (ev) {
      if (ev.target.matches("[data-rule-action]")) syncRow(ev.target.closest("[data-rule]"));
      if (ev.target.closest("[data-rule]")) markDirty();
    });
    form.addEventListener("input", function (ev) { if (ev.target.closest("[data-rule]")) markDirty(); });
    var newOrigin = form.querySelector("[data-new-origin]");
    form.querySelector("[data-add-group]").addEventListener("click", function () {
      var origin = newOrigin.value.trim().replace(/\s+/g, " ");
      if (!origin) { newOrigin.focus(); return; }
      var existing = [].find.call(groupsBox.querySelectorAll("[data-rule-group-section]"), function (sec) {
        return sec.getAttribute("data-origin").toLowerCase() === origin.toLowerCase();
      });
      if (existing) { addRow(existing); newOrigin.value = ""; return; }
      var section = groupTpl.content.firstElementChild.cloneNode(true);
      section.setAttribute("data-origin", origin);
      section.querySelector(".rule-group-head .badge").textContent = origin;
      section.querySelector(".rule-group-head .muted").textContent =
        "Imports whose source is “" + origin + "” or starts with “" + origin + " ”. Checked before General.";
      section.querySelector("[data-add-rule]").textContent = "+ Add rule for " + origin;
      groupsBox.appendChild(section);
      if (chips) addChip(origin);
      if (addGroupBox) addGroupBox.hidden = true;
      newOrigin.value = "";
      addRow(section);
    });
    newOrigin.addEventListener("keydown", function (ev) {
      if (ev.key === "Enter") { ev.preventDefault(); form.querySelector("[data-add-group]").click(); }
    });
    // Disabled selects aren't submitted; send an empty category so the lists stay aligned.
    form.addEventListener("submit", function () {
      form.querySelectorAll("[data-rule]").forEach(function (row) {
        var cat = row.querySelector("[data-rule-category]");
        if (row.querySelector("[data-rule-action]").value === "ignore") cat.value = "";
        cat.disabled = false;
      });
    });
  });

  enhanceCombos(document);

  // ------------------------------------------------------------ import review screen
  var root = document.getElementById("review");
  if (!root) return;
  var data = JSON.parse(document.getElementById("review-data").textContent);
  var rows = data.rows, cats = data.categories, filter = "all", errors = {};

  var STATUS = {
    new: ["New", "badge-info"],
    unchanged: ["Saved", "badge-muted"],
    out_of_sync: ["Out of sync", "badge-warning"],
    deleted: ["Deleted", "badge-danger"],
    match: ["Possible match", "badge-warning"]
  };
  var ACTION_LABEL = { add: "Add", skip: "Skip", keep: "Keep saved", overwrite: "Overwrite", readd: "Save again",
                       same: "Same", different: "Different" };
  var EDITABLE = { add: 1, overwrite: 1, readd: 1, different: 1 };
  // 018: a row whose only choices are Add and Skip gets one toggle button instead of a switch.
  function isToggle(row) { return row.allowed.length === 2 && row.allowed[0] === "add" && row.allowed[1] === "skip"; }
  function isSkipped(row) { return row.action === "skip" && (row.status === "new" || row.status === "deleted") && !row.ignored_by; }

  function catOptions(type, selected) {
    return cats.filter(function (c) { return c.type === type; }).map(function (c) {
      return el("option", { value: c.id, selected: c.id === Number(selected), "data-path": c.path,
                            "data-depth": c.depth, "data-label": c.name }, [c.name]);
    });
  }

  function fieldInput(row, key, attrs, extraClass) {
    var flagged = row.uncertain.indexOf(key) >= 0;
    var input = el("input", Object.assign({
      value: row[key] == null ? "" : row[key],
      "aria-label": key,
      class: (flagged ? "uncertain " : "") + (extraClass || ""),
      title: flagged ? "Please check: this value couldn't be read with confidence" : null,
      oninput: function (e) { row[key] = e.target.value; if (key === "amount") renderSummary(); }
    }, attrs || {}));
    return input;
  }

  function renderRow(row) {
    var editable = !!EDITABLE[row.action];
    var skipped = row.action === "skip" && isToggle(row);
    var tr = el("tr", { class: "rv-row rv-" + row.status + (editable ? "" : " rv-inactive") + (skipped ? " rv-skipped" : "") +
                        (row.status === "match" && !row.action ? " rv-undecided" : ""), "data-status": row.status });
    var st = skipped ? ["Skipped", "badge-muted"] : STATUS[row.status];

    tr.appendChild(el("td", {}, [el("span", { class: "badge " + st[1] }, [st[0]])]));

    var date = fieldInput(row, "date", { type: "date", disabled: !editable });
    tr.appendChild(el("td", { class: "nowrap" }, [date]));

    var desc = fieldInput(row, "description", { disabled: !editable }, "rv-desc");
    tr.appendChild(el("td", { class: "rv-desc-cell" }, [desc]));

    var type = el("select", {
      disabled: !editable, "aria-label": "type",
      class: row.uncertain.indexOf("type") >= 0 ? "uncertain" : "",
      title: row.uncertain.indexOf("type") >= 0 ? "Please check: income or expense couldn't be determined" : null,
      onchange: function (e) {
        row.type = e.target.value;
        var fb = cats.filter(function (c) { return c.type === row.type; })[0];
        row.category_id = fb ? fb.id : null;
        row.parts = null;
        render();
      }
    }, [el("option", { value: "expense", selected: row.type === "expense" }, ["Expense"]),
        el("option", { value: "income", selected: row.type === "income" }, ["Income"])]);
    tr.appendChild(el("td", {}, [type]));

    var amount = fieldInput(row, "amount", { inputmode: "decimal", disabled: !editable }, "rv-amount " + row.type);
    tr.appendChild(el("td", { class: "num" }, [amount]));

    var cat = el("select", {
      disabled: !editable || !!row.parts, "aria-label": "category", "data-combobox": true,
      class: row.uncertain.indexOf("category") >= 0 ? "uncertain" : "",
      title: row.uncertain.indexOf("category") >= 0 ? "Suggested: no earlier choice for this description" : null,
      onchange: function (e) {
        row.category_id = Number(e.target.value);
        row.rule = null;
        row.uncertain = row.uncertain.filter(function (u) { return u !== "category"; });
        // Apply the same choice to other unconfirmed rows with a similar description.
        var others = rows.filter(function (r) {
          return r !== row && r.hint_key && r.hint_key === row.hint_key && r.type === row.type &&
                 r.uncertain.indexOf("category") >= 0 && !r.parts;
        });
        others.forEach(function (r) {
          r.category_id = row.category_id;
          r.uncertain = r.uncertain.filter(function (u) { return u !== "category"; });
        });
        if (others.length) render(); else e.target.classList.remove("uncertain");
      }
    }, catOptions(row.type, row.category_id));
    tr.appendChild(el("td", {}, [row.parts ? el("span", { class: "muted small" }, ["Split into " + row.parts.length]) : cat,
      row.rule && !row.parts ? el("div", { class: "rule-tag" }, ["Rule: " + row.rule]) : null]));

    var pay = el("select", {
      class: "rv-payment", "aria-label": "Payment", disabled: !editable,
      onchange: function (e) { row.payment = e.target.value; }
    }, [["none", "Normal"], ["card", "Paid by credit card"], ["bill", "Card bill payment"]].map(function (o) {
      return el("option", { value: o[0], selected: (row.payment || "none") === o[0] }, [o[1]]);
    }));
    tr.appendChild(el("td", {}, [fieldInput(row, "note", { disabled: !editable || !!row.parts, placeholder: "Note" }), pay]));

    var actions = el("td", { class: "rv-actions" });
    if (row.ignored_by) actions.appendChild(el("div", { class: "rule-tag" }, ["Ignored by rule: " + row.ignored_by]));
    if (isToggle(row)) {
      actions.appendChild(el("button", {
        type: "button", class: "btn btn-sm rv-toggle" + (skipped ? "" : " on"), "aria-pressed": skipped ? "true" : "false",
        title: skipped ? "Skipped: click to add it again" : "Will be added: click to skip",
        onclick: function () { row.action = skipped ? "add" : "skip"; render(); }
      }, [skipped ? "Skipped" : "✓ Add"]));
    } else if (row.status === "match") {
      ["same", "different"].forEach(function (a) {
        actions.appendChild(el("button", {
          type: "button", class: "btn btn-sm rv-choice" + (row.action === a ? " on" : ""), "aria-pressed": row.action === a ? "true" : "false",
          onclick: function () { row.action = a; render(); }
        }, [ACTION_LABEL[a]]));
      });
    } else if (row.allowed.length > 1) {
      var seg = el("div", { class: "segmented small", role: "radiogroup", "aria-label": "Action" });
      row.allowed.forEach(function (a) {
        seg.appendChild(el("label", { class: row.action === a ? "on" : "" }, [
          el("input", { type: "radio", name: "act-" + row.idx, value: a, checked: row.action === a,
                        onchange: function () { row.action = a; render(); } }), ACTION_LABEL[a]]));
      });
      actions.appendChild(seg);
    } else {
      actions.appendChild(el("span", { class: "muted small" }, ["Already saved"]));
    }
    if (editable) {
      actions.appendChild(el("button", {
        type: "button", class: "btn btn-sm btn-ghost",
        onclick: function () {
          if (row.parts) row.parts = null;
          else {
            var total = parseAmount(row.amount) || 0;
            row.parts = [{ amount: toInput(total), category_id: row.category_id, note: row.note || "" },
                         { amount: "", category_id: row.category_id, note: "" }];
          }
          render();
        }
      }, [row.parts ? "Unsplit" : "Split"]));
    }
    tr.appendChild(actions);

    var frag = [tr];
    if (row.status === "out_of_sync" || row.status === "deleted") frag.push(renderCompare(row));
    if (row.status === "match") frag.push(renderManual(row));
    if (row.parts && editable) frag.push(renderParts(row));
    if (errors[row.idx]) {
      frag.push(el("tr", { class: "rv-error-row" }, [el("td", { colspan: 8 }, [el("span", { class: "error-text" }, ["⚠ " + errors[row.idx]])])]));
    }
    return frag;
  }

  function renderCompare(row) {
    var cell = el("td", { colspan: 8 });
    if (row.status === "deleted") {
      cell.appendChild(el("p", { class: "small muted" }, [
        "This transaction was imported before and later deleted. Choose “Save again” to add it back, or “Skip” to leave it deleted."]));
      return el("tr", { class: "rv-compare" }, [cell]);
    }
    var diff = row.diff || [];
    function cls(f) { return diff.indexOf(f) >= 0 ? "diff" : ""; }
    var saved = el("div", { class: "cmp-side" }, [el("div", { class: "cmp-title" }, ["Saved now"])]);
    row.saved.forEach(function (p) {
      saved.appendChild(el("div", { class: "cmp-line" }, [
        el("span", { class: cls("date") }, [p.date]), " · ",
        el("span", { class: cls("amount") + " " + p.type }, [p.amount]), " · ",
        el("span", { class: cls("category") }, [p.category]),
        p.note ? el("span", { class: cls("note") }, [" · " + p.note]) : null,
        el("div", { class: "small muted " + cls("description") }, [p.description])
      ]));
    });
    var orig = row.original || [];
    var stmt = el("div", { class: "cmp-side" }, [el("div", { class: "cmp-title" }, ["From statement (as first saved)"]),
      el("div", { class: "cmp-line" }, [
        row.date, " · ", el("span", { class: row.type }, [row.amount_display]), " · ",
        orig.length ? orig.map(function (o) { return o.category; }).join(" + ") : "",
        el("div", { class: "small muted" }, [row.description])
      ])]);
    var what = diff.indexOf("split") >= 0 ? "split" : "changed: " + diff.join(", ");
    cell.appendChild(el("div", { class: "cmp" }, [
      el("div", { class: "cmp-head warning-text" }, ["⚠ Saved transaction was " + what]), stmt, saved]));
    return el("tr", { class: "rv-compare" }, [cell]);
  }

  function renderManual(row) {
    var m = row.manual;
    var hint = row.action === "same" ? "→ won’t be added again; your entry is linked to this bank row"
      : row.action === "different" ? "→ will be added as a new transaction"
      : "Same date, amount and category · choose Same or Different";
    return el("tr", { class: "rv-compare rv-manual" }, [el("td", { colspan: 8 }, [el("div", { class: "manual-box" }, [
      el("b", {}, ["You typed in by hand:"]), " ",
      el("span", {}, [[m.note || "(no note)", m.date, m.amount, m.category].join(" · ") + (m.card ? " · Card" : "")]), " ",
      el("span", { class: "muted" }, [hint])])])]);
  }

  function renderParts(row) {
    var total = parseAmount(row.amount);
    var box = el("div", { class: "rv-parts" });
    var remaining = el("div", { class: "split-remaining" });
    function update() {
      var sum = 0, bad = false;
      row.parts.forEach(function (p) { var v = parseAmount(p.amount); if (v === null || v <= 0) bad = true; else sum += v; });
      var left = (total || 0) - sum;
      remaining.textContent = left === 0 ? "✓ Parts add up to " + formatIdr(total || 0)
        : (left > 0 ? formatIdr(left) + " left to allocate" : formatIdr(-left) + " too much");
      remaining.className = "split-remaining " + (left === 0 && !bad ? "ok" : "bad");
    }
    row.parts.forEach(function (p, i) {
      box.appendChild(el("div", { class: "split-part" }, [
        el("input", { value: p.amount, inputmode: "decimal", placeholder: "Amount", "aria-label": "Part amount",
                      oninput: function (e) { p.amount = e.target.value; update(); } }),
        el("select", { "aria-label": "Part category", "data-combobox": true,
                       onchange: function (e) { p.category_id = Number(e.target.value); } },
           catOptions(row.type, p.category_id)),
        el("input", { value: p.note, placeholder: "Note", "aria-label": "Part note", oninput: function (e) { p.note = e.target.value; } }),
        el("button", { type: "button", class: "btn btn-sm btn-ghost", disabled: row.parts.length <= 2, "aria-label": "Remove part",
                       onclick: function () { row.parts.splice(i, 1); render(); } }, ["×"])
      ]));
    });
    box.appendChild(el("button", { type: "button", class: "btn btn-sm",
      onclick: function () { row.parts.push({ amount: "", category_id: row.category_id, note: "" }); render(); } }, ["+ Add part"]));
    box.appendChild(remaining);
    update();
    return el("tr", { class: "rv-split" }, [el("td", { colspan: 8 }, [box])]);
  }

  function render() {
    var table = el("table", { class: "table review-table" });
    table.appendChild(el("thead", {}, [el("tr", {}, ["Status", "Date", "Description", "Type", "Amount", "Category", "Note", "Action"]
      .map(function (h, i) { return el("th", { class: i === 4 ? "num" : "" }, [h]); }))]));
    var body = el("tbody");
    rows.forEach(function (r) {
      if (filter === "ignored" ? !r.ignored_by
          : filter === "skipped" ? !isSkipped(r)
          : (r.ignored_by || (filter !== "all" && r.status !== filter))) return;
      renderRow(r).forEach(function (n) { body.appendChild(n); });
    });
    if (!body.children.length) body.appendChild(el("tr", {}, [el("td", { colspan: 8, class: "empty muted" }, ["No rows with this status."])]));
    table.appendChild(body);
    root.innerHTML = "";
    root.appendChild(el("div", { class: "table-wrap" }, [table]));
    enhanceCombos(root);
    renderSummary();
  }

  function renderSummary() {
    var c = { add: 0, overwrite: 0, readd: 0, keep: 0, skip: 0, same: 0, different: 0, open: 0 };
    rows.forEach(function (r) { c[r.action || "open"]++; });
    var parts = [];
    if (c.add + c.readd + c.different) parts.push("Add " + (c.add + c.readd + c.different));
    if (c.overwrite) parts.push("Overwrite " + c.overwrite);
    if (c.keep) parts.push("Keep " + c.keep);
    if (c.skip) parts.push("Skip " + c.skip);
    if (c.same) parts.push("Same as typed in " + c.same);
    if (c.open) parts.push(c.open + " to check");
    document.getElementById("review-summary").textContent = parts.join(" · ");
    var btn = document.getElementById("confirm-import");
    btn.disabled = c.open > 0 || rows.length === 0;
    var gate = document.getElementById("review-gate");
    if (gate) gate.textContent = c.open ? "Check " + c.open + " possible match" + (c.open === 1 ? "" : "es") + " first" : "";
    var skipChip = document.querySelector('[data-filter="skipped"] b');
    if (skipChip) skipChip.textContent = rows.filter(isSkipped).length;
    var openNote = document.getElementById("match-open");
    if (openNote) openNote.hidden = c.open === 0;
  }

  document.querySelectorAll("[data-filter]").forEach(function (b) {
    b.addEventListener("click", function () {
      filter = b.getAttribute("data-filter");
      document.querySelectorAll("[data-filter]").forEach(function (x) { x.classList.toggle("active", x === b); });
      render();
    });
  });
  document.querySelectorAll("[data-bulk]").forEach(function (b) {
    b.addEventListener("click", function () {
      var p = b.getAttribute("data-bulk").split(":");
      rows.forEach(function (r) {
        if (r.status === p[0] && !r.ignored_by && r.allowed.indexOf(p[1]) >= 0) r.action = p[1];
      });
      render();
    });
  });

  document.getElementById("confirm-import").addEventListener("click", function () {
    var btn = this, errBox = document.getElementById("review-error");
    var payload = rows.map(function (r) {
      return { idx: r.idx, status: r.status, action: r.action, date: r.date, description: r.description,
               type: r.type, amount: r.amount, category_id: r.category_id, note: r.note, parts: r.parts || null,
               payment: r.payment || "none" };
    });
    btn.disabled = true; errBox.textContent = "";
    fetch(root.getAttribute("data-confirm-url"), {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": root.getAttribute("data-csrf") },
      body: JSON.stringify({ rows: payload })
    }).then(function (res) { return res.json().then(function (j) { return [res.ok, j]; }); })
      .then(function (r) {
        if (r[0] && r[1].ok) { window.location = r[1].redirect; return; }
        errors = r[1].errors || {};
        errBox.textContent = r[1].error || "Something went wrong.";
        if (Object.keys(errors).length) { filter = "all"; render(); }
        var first = document.querySelector(".rv-error-row");
        if (first) first.scrollIntoView({ behavior: "smooth", block: "center" });
        btn.disabled = false;
      })
      .catch(function () { errBox.textContent = "Couldn't reach the app. Is it still running?"; btn.disabled = false; });
  });

  render();
})();

/* Transactions list: tapping a row (outside its buttons and links) opens the edit page. */
(function () {
  "use strict";
  document.addEventListener("click", function (ev) {
    var row = ev.target.closest && ev.target.closest("[data-href]");
    if (!row || ev.target.closest("a, button, form, input, select, label, summary, details")) return;
    if (row.hasAttribute("data-phone-href") && window.matchMedia("(max-width: 760px)").matches) return; // 024: phones open the item's page
    if (window.getSelection && String(window.getSelection())) return; // selecting text, not tapping
    window.location = row.getAttribute("data-href");
  });
})();

/* 014: sidebar hide/show, theme toggle and floating scroll buttons. Everything also works without JS
   (the buttons are plain forms and links); this only makes them instant. Preferences live in cookies. */
(function () {
  "use strict";
  var YEAR = 400 * 24 * 3600;
  function setCookie(name, value) { document.cookie = name + "=" + value + "; Max-Age=" + YEAR + "; Path=/; SameSite=Lax"; }
  var root = document.documentElement;

  var collapse = document.querySelector("[data-collapse-nav]");
  if (collapse) {
    collapse.addEventListener("click", function (ev) {
      ev.preventDefault();
      var on = document.body.classList.toggle("nav-collapsed");
      setCookie("ui_nav", on ? "collapsed" : "open");
      var label = on ? "Show menu" : "Hide menu";
      collapse.setAttribute("aria-label", label);
      collapse.setAttribute("title", label);
      collapse.setAttribute("aria-expanded", on ? "false" : "true");
      var hidden = collapse.form && collapse.form.querySelector("[name=collapsed]");
      if (hidden) hidden.value = on ? "0" : "1";
    });
  }

  function systemDark() { return window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches; }
  function isDark() {
    var t = root.getAttribute("data-theme");
    return t ? t === "dark" : systemDark();
  }
  var toggle = document.querySelector("[data-theme-toggle]");
  function syncToggle() {
    if (!toggle) return;
    var next = isDark() ? "light" : "dark";
    toggle.setAttribute("aria-label", "Switch to " + next + " theme");
    var hidden = toggle.form && toggle.form.querySelector("[name=theme]");
    if (hidden) hidden.value = next;
  }
  if (toggle) {
    syncToggle();
    toggle.addEventListener("click", function (ev) {
      ev.preventDefault();
      var next = isDark() ? "light" : "dark";
      root.setAttribute("data-theme", next);
      setCookie("ui_theme", next);
      syncToggle();
    });
  }

  var nav = document.querySelector(".float-nav");
  function syncFloat() {
    if (!nav) return;
    var scrollable = document.documentElement.scrollHeight > window.innerHeight + 80;
    nav.classList.toggle("is-hidden", !scrollable);
  }
  syncFloat();
  window.addEventListener("resize", syncFloat);
  window.addEventListener("load", syncFloat);
  document.addEventListener("toggle", syncFloat, true); // <details> opening makes the page longer
})();

/* 014b: kebab menus, the collapsible Add transaction form, and filter bars that apply on change. */
(function () {
  "use strict";
  function closeKebabs(except) {
    document.querySelectorAll("details.kebab[open]").forEach(function (d) { if (d !== except) d.removeAttribute("open"); });
  }
  document.addEventListener("click", function (ev) {
    var k = ev.target.closest && ev.target.closest("details.kebab");
    closeKebabs(k);
    if (k && ev.target.closest(".kebab-item") && !ev.target.closest("form")) k.removeAttribute("open");
  });
  document.addEventListener("keydown", function (ev) {
    if (ev.key === "Escape") {
      var open = document.querySelector("details.kebab[open]");
      if (open) { open.removeAttribute("open"); open.querySelector("summary").focus(); }
    }
  });
  function openAdd() {
    var add = location.hash.length > 1 && document.getElementById(location.hash.slice(1));
    if (add && add.tagName === "DETAILS") {
      add.open = true;
      var f = add.querySelector("input[name=amount], input[name=start_date], input[name=name], input:not([type=hidden])");
      if (f) setTimeout(function () { f.focus(); }, 50);
    }
  }
  openAdd();
  window.addEventListener("hashchange", openAdd);
  document.querySelectorAll("form[data-autosubmit]").forEach(function (form) {
    var dir = form.querySelector("[data-sort-dir]");
    form.addEventListener("change", function (ev) {
      if (ev.target.name === "sort" && dir) dir.value = ev.target.selectedOptions[0].getAttribute("data-dir") || "desc";
      if (ev.target.tagName === "SELECT") form.submit();
    });
  });
})();

/* 014b: import drop zone shows the chosen files. */
(function () {
  "use strict";
  document.querySelectorAll("[data-dropzone]").forEach(function (form) {
    var input = form.querySelector(".drop-input"), out = form.querySelector("[data-drop-files]"), drop = form.querySelector(".drop");
    function show() {
      var names = [].map.call(input.files || [], function (f) { return f.name; });
      out.textContent = names.length ? names.length + " file" + (names.length === 1 ? "" : "s") + ": " + names.join(", ") : "";
      drop.classList.toggle("has-files", names.length > 0);
    }
    input.addEventListener("change", show);
    ["dragenter", "dragover"].forEach(function (t) { drop.addEventListener(t, function () { drop.classList.add("is-over"); }); });
    ["dragleave", "drop"].forEach(function (t) { drop.addEventListener(t, function () { drop.classList.remove("is-over"); }); });
  });
})();

/* 014b: buttons that open a hidden form box (New period, Add category). */
(function () {
  "use strict";
  document.addEventListener("click", function (ev) {
    var b = ev.target.closest && ev.target.closest("[data-open-details]");
    if (!b) return;
    var d = document.getElementById(b.getAttribute("data-open-details"));
    if (!d) return;
    ev.preventDefault();
    d.open = !d.open;
    if (d.open) { var f = d.querySelector("input:not([type=hidden]), select"); if (f) f.focus(); }
  });
})();

/* 015: the × inside a budget field empties it (Save budgets still applies it). */
(function () {
  "use strict";
  document.addEventListener("click", function (ev) {
    var b = ev.target.closest && ev.target.closest("[data-clear-input]");
    if (!b) return;
    var input = b.parentElement.querySelector("input");
    input.value = "";
    input.dispatchEvent(new Event("input", { bubbles: true }));
    input.dispatchEvent(new Event("change", { bubbles: true }));
    input.focus();
  });
})();

// 017: Copy buttons (redirect URIs on Settings › Sign-in).
(function () {
  document.addEventListener("click", function (ev) {
    var btn = ev.target.closest && ev.target.closest("[data-copy]");
    if (!btn) return;
    var text = btn.getAttribute("data-copy");
    var done = function () { var t = btn.textContent; btn.textContent = "Copied"; setTimeout(function () { btn.textContent = t; }, 1500); };
    if (navigator.clipboard && window.isSecureContext) {
      navigator.clipboard.writeText(text).then(done, function () {});
    } else {
      var ta = document.createElement("textarea");
      ta.value = text; ta.setAttribute("readonly", ""); ta.style.position = "fixed"; ta.style.opacity = "0";
      document.body.appendChild(ta); ta.select();
      try { document.execCommand("copy"); done(); } catch (e) {}
      document.body.removeChild(ta);
    }
  });
})();

/* 020: back on a list after editing a row: scroll to that row (#row-<id>.<next>.<prev>) and flash it.
   If the row is gone (deleted, filtered out), land on its old neighbour instead, without the flash. */
(function () {
  "use strict";
  var m = /^#row-([\d.]+)$/.exec(window.location.hash || "");
  if (!m) return;
  var ids = m[1].split(".").filter(Boolean);
  function go() {
    for (var i = 0; i < ids.length; i++) {
      var el = document.getElementById("row-" + ids[i]);
      if (!el) continue;
      el.scrollIntoView({ block: "center", behavior: "instant" });
      if (i === 0) {
        el.classList.add("row-flash");
        setTimeout(function () { el.classList.remove("row-flash"); }, 2200);
      }
      break;
    }
    // Drop the hash so a reload or the next back doesn't jump again.
    if (window.history.replaceState) window.history.replaceState(null, "", window.location.pathname + window.location.search);
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", go); else go();
})();

/* 021: while a date-sorted Transactions list scrolls, a date tab rides next to the scroll bar with the
   date of the first row you can see. It fades ~1.5 s after scrolling stops. */
(function () {
  "use strict";
  var list = document.querySelector("[data-date-tab]");
  if (!list) return;
  var rows = [].slice.call(list.querySelectorAll(".tx-item[data-date]"));
  if (rows.length < 2) return;
  var tab = document.createElement("div");
  tab.className = "date-tab";
  tab.setAttribute("role", "status");
  tab.setAttribute("aria-live", "polite");
  var thumb = document.createElement("div");
  thumb.className = "date-thumb";
  thumb.setAttribute("aria-hidden", "true");
  document.body.appendChild(thumb);
  document.body.appendChild(tab);
  var timer = null, ticking = false;

  function topEdge() {
    var bar = document.querySelector(".topbar");
    return bar ? Math.max(bar.getBoundingClientRect().bottom, 0) : 0;
  }
  function firstVisible(edge) {
    var lo = 0, hi = rows.length - 1, ans = rows.length - 1;
    while (lo <= hi) {   // rows are in page order: binary search the first one you can really see
      var mid = (lo + hi) >> 1;
      var r = rows[mid].getBoundingClientRect();
      if (r.top + r.height / 2 > edge) { ans = mid; hi = mid - 1; } else lo = mid + 1;   // at least half of it shows
    }
    return rows[ans];
  }
  function update() {
    ticking = false;
    var doc = document.documentElement, max = doc.scrollHeight - window.innerHeight;
    if (max < window.innerHeight * 0.5) return;            // short list: nothing to show
    var edge = topEdge();
    var row = firstVisible(edge);
    tab.textContent = row.getAttribute("data-date");
    var frac = Math.min(Math.max(window.scrollY / max, 0), 1);
    var room = window.innerHeight - edge - 16 - 48;
    var y = edge + 8 + Math.round(frac * room);
    thumb.style.top = y + "px";
    tab.style.top = (y + 8) + "px";
    tab.classList.add("on"); thumb.classList.add("on");
    clearTimeout(timer);
    timer = setTimeout(function () { tab.classList.remove("on"); thumb.classList.remove("on"); }, 1500);
  }
  window.addEventListener("scroll", function () {
    if (!ticking) { ticking = true; window.requestAnimationFrame(update); }
  }, { passive: true });

})();

(function () {
  // 023: a new transaction starts on the date of the last one added in this browser (same day only).
  document.querySelectorAll("[data-remember-date]").forEach(function (input) {
    var today = input.defaultValue, key = "budget:last-add-date";
    var form = input.form, btn = form.querySelector("[data-date-today]");
    function sync() { if (btn) btn.hidden = input.value === today; }
    function set(v) {
      input.value = v; sync();
      input.dispatchEvent(new Event("input", { bubbles: true }));
      input.dispatchEvent(new Event("change", { bubbles: true }));
    }
    try {
      var saved = JSON.parse(window.localStorage.getItem(key) || "null");
      if (saved && saved.day === today && saved.date) set(saved.date);
    } catch (e) { /* storage unavailable: start at today */ }
    sync();
    input.addEventListener("change", sync);
    input.addEventListener("input", sync);
    if (btn) btn.addEventListener("click", function () { set(today); });
    form.addEventListener("submit", function () {
      try { window.localStorage.setItem(key, JSON.stringify({ date: input.value, day: today })); } catch (e) { /* ignore */ }
    });
  });
})();

(function () {
  // 024: on phones, tapping a budget row opens that category's own page (no pop-up menus).
  var phone = window.matchMedia("(max-width: 760px)");
  document.addEventListener("click", function (ev) {
    if (!phone.matches) return;
    var row = ev.target.closest("[data-phone-href]");
    if (!row || ev.target.closest(".tree-toggle, .kebab, form")) return;
    ev.preventDefault();
    window.location = row.getAttribute("data-phone-href");
  });
})();

(function () {
  // 024: Filters page keeps the sort direction in step with the chosen sort.
  document.querySelectorAll(".filter-page").forEach(function (form) {
    var dir = form.querySelector("[data-sort-dir]");
    form.addEventListener("change", function (ev) {
      if (ev.target.name === "sort" && dir) dir.value = ev.target.selectedOptions[0].getAttribute("data-dir") || "desc";
    });
  });
})();

(function () {
  // 027: "Use “Dec 2026”" fills a suggested value into its field.
  document.addEventListener("click", function (ev) {
    var b = ev.target.closest("[data-fill]");
    if (!b) return;
    ev.preventDefault();
    var input = document.querySelector(b.getAttribute("data-fill"));
    if (input) { input.value = b.getAttribute("data-value"); input.focus(); }
  });
})();

(function () {
  // 026: "Show all" reveals the hidden older items of a list in place. A link to a hidden item
  // (e.g. #share-12 after recording a repayment) reveals its list first.
  function reveal(box) {
    if (!box) return;
    box.querySelectorAll("[data-more][hidden]").forEach(function (el) { el.hidden = false; });
    document.querySelectorAll('[data-show-all="' + box.id + '"]').forEach(function (b) { b.hidden = true; });
  }
  document.addEventListener("click", function (ev) {
    var btn = ev.target.closest && ev.target.closest("[data-show-all]");
    if (btn) reveal(document.getElementById(btn.getAttribute("data-show-all")));
  });
  var id = decodeURIComponent((location.hash || "").slice(1));
  var target = id && document.getElementById(id);
  if (target && target.closest("[data-more][hidden]")) {
    reveal(target.parentElement.closest("[id]"));
    var det = target.closest("details");
    if (det) det.open = true;
    target.scrollIntoView({ block: "center", behavior: "instant" });
  }
})();

(function () {
  // 028: Cancel inside a <details> form closes it.
  document.addEventListener("click", function (ev) {
    var b = ev.target.closest && ev.target.closest("[data-close-details]");
    if (b) { var d = b.closest("details"); if (d) d.open = false; }
  });
})();
