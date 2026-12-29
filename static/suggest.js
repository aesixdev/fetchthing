// The search box: suggestions while typing, and / commands.
//
// Suggestions: past searches that found something, words from your documents, and spelled-out
// names of acronyms.
//
// Commands: type "/" for the list. Some narrow the search and ask what to narrow it to
// (/folder, /type, /new); the rest change what the search does (/images, /open, /facts,
// /commands, /compare). Each choice becomes a chip in the box: x (or Backspace in an empty
// box) removes it. The chips are carried by hidden inputs (in, folder, kind, when, open), the
// same ones the filters beside the results use, so links and the back button keep working.
(function () {
  var COMMANDS = [
    {name: "folder", hint: "Search in one collection or folder", options: "targets"},
    {name: "type", hint: "Only one kind of file: pdf, slides, word, zip…", options: "kinds"},
    {name: "new", hint: "Only files changed in the past week, month or year", options: "whens"},
    {name: "images", hint: "Search the pictures in your documents", chip: "Images", ph: "Search the pictures"},
    {name: "documents", hint: "Whole documents, with covers, like a library", chip: "Documents", ph: "Search whole documents"},
    {name: "open", hint: "Open the best match straight away", chip: "Open", ph: "Search, and open the best match"},
    {name: "facts", hint: "A card about a topic, put together from your documents", chip: "Facts", ph: "A topic, e.g. hsrp"},
    {name: "commands", hint: "The commands used for a topic", chip: "Commands", ph: "A topic, e.g. dhcp snooping"},
    {name: "compare", hint: "Two things side by side: /compare hsrp vrrp", chip: "Compare", ph: "Two things, e.g. hsrp vrrp"},
    {name: "help", hint: "How to use fetchthing", go: "/help"}
  ];
  function command(name) { for (var i = 0; i < COMMANDS.length; i++) if (COMMANDS[i].name === name) return COMMANDS[i]; return null; }

  document.querySelectorAll("input.box[name=q]").forEach(function (box) {
    var form = box.form, list = document.createElement("ul"), items = [], at = -1, timer, typed = box.value, last = null;
    var dataEl = form.querySelector("script.ft-commands"), data = {targets: [], kinds: [], whens: []};
    try { if (dataEl) data = JSON.parse(dataEl.textContent); } catch (e) {}
    if (data.place) command("folder").hint = "Search in one " + data.place + " or folder";
    var plain = box.getAttribute("placeholder") || "";
    var homeAction = form.getAttribute("action") || "/";
    var PAGES = {images: "/images", documents: "/documents"};  // modes that are a tab of their own
    var mode = homeAction === "/images" ? "images" : homeAction === "/documents" ? "documents" : "";  // a tab starts in its mode

    // The box and its chips sit in a wrapper, so the chips can sit inside the box's left edge.
    var wrap = document.createElement("span"), chips = document.createElement("span");
    wrap.className = "boxwrap"; chips.className = "cmdchips";
    box.parentNode.insertBefore(wrap, box); wrap.appendChild(chips); wrap.appendChild(box);
    list.className = "sugg"; list.setAttribute("role", "listbox"); list.hidden = true;
    form.classList.add("has-sugg"); wrap.appendChild(list);
    box.setAttribute("role", "combobox"); box.setAttribute("aria-autocomplete", "list"); box.setAttribute("aria-expanded", "false");

    // ------------------------------------------------------------ chips <-> hidden inputs
    function field(name) { return form.querySelector("input[type=hidden][name='" + name + "']"); }
    function get(name) { var f = field(name); return f ? f.value : ""; }
    function set(name, value) {
      var f = field(name);
      if (!value) { if (f && name !== "in") f.remove(); else if (f) f.value = ""; return; }
      if (!f) { f = document.createElement("input"); f.type = "hidden"; f.name = name; form.appendChild(f); }
      f.value = value;
    }
    var listing = !box.value && !!(get("in") || get("kind") || get("when"));  // a folder's files, without a search
    var onResults = !!box.value || listing;               // a results page: removing a chip searches again
    function labelFor(listName, key) {
      var l = data[listName] || [];
      for (var i = 0; i < l.length; i++) if (l[i].key === key) return l[i].label;
      return key;
    }
    function chipList() {  // in the order they were added, more or less: where, what kind, how new, then the mode
      var out = [];
      if (get("in")) out.push({tag: "In", text: get("in") + (get("folder") ? " / " + (get("folder") === "." ? "(top)" : get("folder")) : ""), drop: function () { set("in", ""); set("folder", ""); }});
      if (get("kind")) out.push({tag: "Type", text: labelFor("kinds", get("kind")), drop: function () { set("kind", ""); }});
      if (get("when")) out.push({tag: "New", text: labelFor("whens", get("when")), drop: function () { set("when", ""); }});
      if (mode) out.push({tag: command(mode).chip, text: "", drop: function () { setMode(""); }});
      return out;
    }
    function drawChips() {
      chips.innerHTML = "";
      var all = chipList();
      all.forEach(function (c) {
        var el = document.createElement("span"), tag = document.createElement("span"), x = document.createElement("button");
        el.className = "cmdchip";
        tag.className = "cmdchip-tag"; tag.textContent = c.tag; el.appendChild(tag);
        if (c.text) { var t = document.createElement("span"); t.className = "cmdchip-text"; t.textContent = c.text; t.title = c.text; el.appendChild(t); }
        x.type = "button"; x.className = "cmdchip-x"; x.textContent = "×";
        x.setAttribute("aria-label", "Remove " + c.tag + (c.text ? " " + c.text : ""));
        x.addEventListener("mousedown", function (e) { e.preventDefault(); });
        x.addEventListener("click", function () { c.drop(); drawChips(); afterChange(); });
        el.appendChild(x); chips.appendChild(el);
      });
      box.style.paddingLeft = all.length ? (chips.offsetLeft + chips.offsetWidth + 12) + "px" : "";
      box.setAttribute("placeholder", mode ? command(mode).ph : all.length ? "Search, or press Enter to list the files" : plain);
    }
    function afterChange() {  // a chip was removed
      if (onResults && (box.value.trim() || listing)) submit(); else box.focus();
    }
    function setMode(name) {
      mode = name;
      form.setAttribute("action", PAGES[name] || "/");
      set("open", name === "open" ? "1" : "");
    }

    // ------------------------------------------------------------ the list under the box
    function place() {
      list.style.left = "0px";
      list.style.top = (box.offsetHeight - 1) + "px";  // joined to the box, as one panel
      list.style.width = box.offsetWidth + "px";
    }
    function close() { list.hidden = true; at = -1; items = []; box.setAttribute("aria-expanded", "false"); wrap.classList.remove("listing"); }
    function open() {
      if (!items.length || document.activeElement !== box) return close();
      place(); list.hidden = false; box.setAttribute("aria-expanded", "true"); wrap.classList.add("listing");
    }
    function row(li, main, side, mainClass) {
      var a = document.createElement("span"); a.className = mainClass; a.textContent = main; li.appendChild(a);
      if (side) { var b = document.createElement("span"); b.className = "sugg-side"; b.textContent = side; li.appendChild(b); }
    }
    function render(kind) {  // kind: "words" (typed is the search), "commands" or "options"
      list.innerHTML = ""; list.className = "sugg" + (kind === "words" ? "" : " sugg-cmds");
      items.forEach(function (it, i) {
        var li = document.createElement("li"), t = typed.toLowerCase();
        li.setAttribute("role", "option");
        if (it.type === "word") {
          if (it.word.indexOf(t) === 0) { li.textContent = t; var b = document.createElement("b"); b.textContent = it.word.slice(t.length); li.appendChild(b); }
          else li.textContent = it.word;
        } else if (it.type === "command") row(li, "/" + it.cmd.name, it.cmd.hint, "sugg-cmd");
        else row(li, it.label, it.side, "sugg-opt");
        li.addEventListener("mousedown", function (e) { e.preventDefault(); pick(i); });
        list.appendChild(li);
      });
      at = kind === "words" ? -1 : 0;  // a command list starts on its first row, so Enter picks it
      mark(kind !== "words");
      open();
    }
    function mark(keepText) {
      Array.prototype.forEach.call(list.children, function (li, i) { li.classList.toggle("on", i === at); });
      if (!keepText && items.length && items[0].type === "word") box.value = at >= 0 ? items[at].word : typed;
      var on = list.children[at]; if (on && on.scrollIntoView) on.scrollIntoView({block: "nearest"});
    }

    // "/fo" -> matching commands; "/folder wire" -> the folders matching "wire"
    function slash(v) {
      var m = /^\/(\S*)(\s+([\s\S]*))?$/.exec(v);
      if (!m) return false;
      var name = m[1].toLowerCase(), rest = (m[3] || "").toLowerCase(), cmd = command(name);
      if (cmd && cmd.options && m[2] !== undefined) {
        var opts = cmd.options === "targets"
          ? data.targets.map(function (t) { return {type: "option", cmd: cmd, label: t.label, side: t.kind, value: t}; })
          : data[cmd.options].map(function (o) { return {type: "option", cmd: cmd, label: o.label, side: "", value: o}; });
        items = opts.filter(function (o) { return !rest || o.label.toLowerCase().indexOf(rest) >= 0; });
        if (!items.length) items = [{type: "option", cmd: cmd, label: "Nothing matches “" + rest + "”", side: "", value: null}];
        render("options");
        return true;
      }
      items = COMMANDS.filter(function (c) { return c.name.indexOf(name) === 0; })
                      .map(function (c) { return {type: "command", cmd: c}; });
      if (!items.length) items = COMMANDS.map(function (c) { return {type: "command", cmd: c}; });
      render("commands");
      return true;
    }
    function pick(i) {
      var it = items[i];
      if (!it) return;
      if (it.type === "word") { box.value = it.word; close(); submit(); return; }
      if (it.type === "command") {
        if (it.cmd.go) { window.location.href = it.cmd.go; return; }
        if (it.cmd.options) { box.value = "/" + it.cmd.name + " "; typed = box.value; slash(box.value); return; }
        setMode(it.cmd.name);
      } else {
        if (!it.value) return;
        if (it.cmd.name === "folder") { set("in", it.value["in"]); set("folder", it.value.folder); }
        else if (it.cmd.name === "type") set("kind", it.value.key);
        else if (it.cmd.name === "new") set("when", it.value.key);
      }
      box.value = ""; typed = ""; close(); drawChips(); box.focus();
    }
    function fetchFor(v) {
      if (v.trim().length < 2) return close();
      if (v === last) return; last = v;
      fetch("/suggest?q=" + encodeURIComponent(v)).then(function (r) { return r.json(); })
        .then(function (w) {
          if (v !== typed) return;
          items = w.map(function (x) { return {type: "word", word: x}; });
          if (items.length) render("words"); else close();
        }).catch(function () {});
    }

    // ------------------------------------------------------------ searching
    function query() {  // what is actually searched for, given the mode
      var q = box.value.trim();
      if (!q) return q;
      if (mode === "facts" && !/\b(facts?|stats?|info|overview|summary)$/i.test(q)) return q + " facts";
      if (mode === "commands" && !/\bcommands?$/i.test(q)) return q + " commands";
      if (mode === "compare" && !/\s(vs\.?|versus|and|or)\s|,/i.test(q)) {
        var w = q.split(/\s+/);
        return w.length > 1 ? w[0] + " vs " + w.slice(1).join(" ") : q;
      }
      return q;
    }
    function submit() {
      if (/^\//.test(box.value)) { slash(box.value); return; }  // never search for "/fold"
      box.value = query();
      form.submit();
    }
    form.addEventListener("submit", function (e) { e.preventDefault(); submit(); });

    box.addEventListener("input", function () {
      typed = box.value; clearTimeout(timer);
      if (/^\//.test(typed)) { last = null; slash(typed); return; }
      timer = setTimeout(function () { fetchFor(typed); }, 120);
    });
    box.addEventListener("keydown", function (e) {
      var commands = !list.hidden && items.length && items[0].type !== "word";
      if (e.key === "Backspace" && !box.value && box.selectionStart === 0) {  // remove the last chip
        var all = chipList();
        if (all.length) { all[all.length - 1].drop(); drawChips(); e.preventDefault(); }
        return;
      }
      if (list.hidden) return;
      if (e.key === "ArrowDown") { at = (at + 1) % items.length; mark(commands); e.preventDefault(); }
      else if (e.key === "ArrowUp") { at = at <= 0 ? items.length - 1 : at - 1; mark(commands); e.preventDefault(); }
      else if (e.key === "Escape") { if (!commands) box.value = typed; close(); }
      else if ((e.key === "Enter" || e.key === "Tab") && commands) { e.preventDefault(); pick(at < 0 ? 0 : at); }
    });
    box.addEventListener("blur", function () { setTimeout(close, 100); });
    box.addEventListener("focus", function () { if (/^\//.test(box.value)) slash(box.value); });
    window.addEventListener("resize", function () { if (!list.hidden) place(); drawChips(); });

    // A results page arrives with its choices in hidden inputs: show them as chips.
    if (document.readyState === "complete") drawChips(); else window.addEventListener("load", drawChips);
    drawChips();
  });
})();
