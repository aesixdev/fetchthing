// AI overview: ask the server for it after the results have loaded, so search never waits on the model.
(function () {
  var box = document.getElementById("overview");
  if (!box) return;
  var body = box.querySelector(".ov-body"), status = box.querySelector(".ov-status"),
      sources = box.querySelector(".ov-sources"), foot = box.querySelector(".ov-foot"),
      flagNote = box.querySelector(".ov-flag-note");
  var newTab = box.getAttribute("data-newtab") === "1";
  var fallback = document.querySelector(".answer[data-fallback]");  // the passage, hidden while the AI answers

  function message(text, retry) {
    body.innerHTML = "";
    var p = document.createElement("div");
    p.className = "muted";
    p.textContent = text;
    body.appendChild(p);
    if (retry) {
      var b = document.createElement("button");
      b.type = "button";
      b.className = "ov-go";
      b.textContent = "Try again";
      b.addEventListener("click", run);
      body.appendChild(b);
    }
  }

  function showSources(list) {
    sources.innerHTML = "";
    list.forEach(function (s) {
      var a = document.createElement("a");
      a.className = "ov-src";
      var q = encodeURIComponent(box.getAttribute("data-q"));
      a.href = s.url ? s.url + "&q=" + q :  // a file inside a zip
               "/view/" + s.path.split("/").map(encodeURIComponent).join("/") + "?q=" + q + (s.page ? "&page=" + s.page : "");
      if (newTab) { a.target = "_blank"; a.rel = "noopener"; }
      var n = document.createElement("span");
      n.className = "ov-n";
      n.textContent = s.n;
      a.appendChild(n);
      a.appendChild(document.createTextNode(s.name + (s.page ? " · " + s.page_label + " " + s.page : "")));
      sources.appendChild(a);
    });
    sources.hidden = !list.length;
  }

  function run() {
    body.innerHTML = '<div class="ov-wait"><span class="ov-dot"></span><span class="ov-dot"></span>' +
                     '<span class="ov-dot"></span> Reading your documents…</div>';
    sources.hidden = true;
    foot.hidden = true;
    var t0 = Date.now();
    status.textContent = "";
    var tick = setInterval(function () { status.textContent = Math.round((Date.now() - t0) / 1000) + "s"; }, 1000);
    var url = "/overview?q=" + encodeURIComponent(box.getAttribute("data-q")) +
              "&in=" + encodeURIComponent(box.getAttribute("data-in"));
    fetch(url).then(function (r) { return r.json(); }).then(function (d) {
      if (d.error && fallback) fallback.hidden = false;  // the AI isn't working: the passage is still useful
      clearInterval(tick);
      if (d.html) {
        body.innerHTML = '<div class="ov-text">' + d.html + "</div>";  // escaped on the server
        if (newTab) body.querySelectorAll("a").forEach(function (a) { a.target = "_blank"; a.rel = "noopener"; });
        showSources(d.sources || []);
        foot.hidden = false;
        flagNote.hidden = !d.flags;
        status.textContent = d.cached ? "saved" : (d.stats && d.stats.seconds ? d.stats.seconds + "s" : "");
      } else if (d.none && fallback) {  // nothing to say: show the best passage instead, as without the AI
        box.hidden = true;
        fallback.hidden = false;
      } else if (d.none) {
        message(d.none, false);
        status.textContent = "";
      } else {
        message(d.error || "Something went wrong.", true);
        status.textContent = "";
      }
    }).catch(function () {
      clearInterval(tick);
      if (fallback) fallback.hidden = false;
      message("The AI overview couldn't be loaded.", true);
      status.textContent = "";
    });
  }

  var ask = document.getElementById("ov-ask");  // next to Tools: the box appears when it's asked for
  if (ask) ask.addEventListener("click", function () { ask.hidden = true; box.hidden = false; run(); });
  if (box.getAttribute("data-auto") === "1") run();
})();
