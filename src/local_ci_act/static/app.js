"use strict";
var app = document.getElementById("app");
var timer = null;
var MAX_LINES = 8000;
var tokenMatch = /^#token=([A-Za-z0-9_-]+)$/.exec(location.hash);
if (tokenMatch) {
  sessionStorage.setItem("lciToken", tokenMatch[1]);
  history.replaceState(null, "", location.pathname + "#/");
}
var token = sessionStorage.getItem("lciToken") || "";

function h(tag, props) {
  var node = document.createElement(tag);
  props = props || {};
  Object.keys(props).forEach(function (k) {
    if (k === "class") node.className = props[k];
    else if (k.slice(0, 2) === "on") node.addEventListener(k.slice(2), props[k]);
    else if (k in node) node[k] = props[k];
    else node.setAttribute(k, props[k]);
  });
  for (var i = 2; i < arguments.length; i++) {
    var kid = arguments[i];
    if (kid == null) continue;
    node.appendChild(typeof kid === "string" || typeof kid === "number" ? document.createTextNode(String(kid)) : kid);
  }
  return node;
}

function api(path, opts) {
  opts = opts || {};
  var init = { method: opts.method || "GET", headers: { Authorization: "Bearer " + token } };
  if (init.method === "POST") {
    init.headers["X-Act-UI"] = "1";
    init.headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(opts.body || {});
  }
  return fetch(path, init).then(function (r) {
    if (r.status === 401) {
      clearTimer();
      app.replaceChildren(h("div", { class: "empty" }, "Session expired or missing. Run lci ui to open the dashboard."));
      throw new Error("unauthorized");
    }
    return r.json().then(function (data) {
      if (!r.ok) throw new Error(data.error || "request failed");
      return data;
    });
  });
}

function toast(msg) {
  var t = h("div", { class: "toast" }, msg);
  document.body.appendChild(t);
  setTimeout(function () { t.remove(); }, 3500);
}

function fmtDur(ms) {
  if (ms == null) return "-";
  if (ms < 1000) return ms + " ms";
  var s = ms / 1000;
  if (s < 60) return s.toFixed(1) + " s";
  var m = Math.floor(s / 60);
  return m + "m " + Math.round(s - m * 60) + "s";
}
function runMs(r) { return r.status === "running" ? Date.now() - new Date(r.started_at).getTime() : r.duration_ms; }
function fmtTime(iso) { return iso ? new Date(iso).toLocaleString() : "-"; }
function badge(status) { return h("span", { class: "badge " + status }, status); }
function cmdText(r) { return ["act"].concat(r.command_args).join(" "); }

function clearTimer() { if (timer) { clearInterval(timer); timer = null; } }

var filters = { repo: "", status: "all", q: "" };

function renderList() {
  clearTimer();
  var tbody = h("tbody");
  var repoSel = h("select", { onchange: function () { filters.repo = repoSel.value; load(); } });
  var search = h("input", { type: "search", placeholder: "Search repo, branch, command, commit", value: filters.q,
    oninput: function () { filters.q = search.value; load(); } });
  var seg = h("div", { class: "seg" });
  ["all", "success", "failure", "running"].forEach(function (s) {
    seg.appendChild(h("button", { class: filters.status === s ? "on" : "", onclick: function () {
      filters.status = s;
      Array.prototype.forEach.call(seg.children, function (b) { b.className = b.textContent === s ? "on" : ""; });
      load();
    } }, s));
  });
  var days = h("select", { title: "Delete finished runs older than" },
    h("option", { value: "7" }, "older than 7 days"), h("option", { value: "1" }, "older than 1 day"),
    h("option", { value: "30" }, "older than 30 days"), h("option", { value: "0" }, "all finished"));
  var clearBtn = h("button", { class: "danger", onclick: function () {
    if (!confirm("Delete finished runs and logs (" + days.options[days.selectedIndex].text + ")?")) return;
    api("/api/clear", { method: "POST", body: { days: Number(days.value) } })
      .then(function (r) { toast("Deleted " + r.deleted + " runs"); load(); })
      .catch(function (e) { toast(e.message); });
  } }, "Clear Old Runs");
  app.replaceChildren(
    h("div", { class: "toolbar" }, repoSel, seg, search, h("span", { class: "grow" }), days, clearBtn),
    h("div", { class: "card" }, h("table", null,
      h("thead", null, h.apply(null, ["tr", null].concat(["Status", "Repository", "Branch", "Command", "Duration", "Started"].map(function (t) { return h("th", null, t); })))),
      tbody)));

  function load() {
    var qs = new URLSearchParams({ repo: filters.repo, status: filters.status, q: filters.q });
    api("/api/runs?" + qs).then(function (data) {
      var current = repoSel.value || filters.repo;
      repoSel.replaceChildren(h("option", { value: "" }, "All repositories"));
      data.repos.forEach(function (r) { repoSel.appendChild(h("option", { value: r, selected: r === current }, r)); });
      tbody.replaceChildren();
      if (!data.runs.length) {
        tbody.appendChild(h("tr", null, h("td", { colSpan: 6, class: "empty" }, "No runs recorded yet")));
        return;
      }
      data.runs.forEach(function (r) {
        tbody.appendChild(h("tr", { onclick: function () { location.hash = "#/run/" + r.id; } },
          h("td", null, badge(r.status)),
          h("td", null, r.repo_name),
          h("td", { class: "mono" }, r.git_branch || "-", r.git_commit ? h("span", { class: "muted" }, " " + r.git_commit.slice(0, 7)) : null),
          h("td", { class: "mono" }, cmdText(r)),
          h("td", null, fmtDur(runMs(r))),
          h("td", { class: "muted" }, fmtTime(r.started_at))));
      });
    }).catch(function (e) { toast(e.message); });
  }
  load();
  timer = setInterval(load, 3000);
}

function renderRun(id) {
  clearTimer();
  var summary = h("div", { class: "summary" });
  var jobsBox = h("div", { class: "card" });
  var rerunBtn = h("button", { class: "primary" }, "Re-run");
  var search = h("input", { type: "search", placeholder: "Search log" });
  var jobSel = h("select", null, h("option", { value: "" }, "All jobs"));
  var onlyMatches = h("input", { type: "checkbox" });
  var follow = h("input", { type: "checkbox", checked: true });
  var logEl = h("pre", { id: "log" });
  var note = "Loading log...";
  var count = h("span", { class: "muted" }, note);
  var lines = [];
  var offset = 0;
  var openJobs = {};
  var knownJobs = "";
  var shownCount = 0;
  var rendered = 0;

  rerunBtn.addEventListener("click", function () {
    rerunBtn.disabled = true;
    api("/api/runs/" + id + "/rerun", { method: "POST" })
      .then(function (r) { location.hash = "#/run/" + r.id; })
      .catch(function (e) { toast(e.message); rerunBtn.disabled = false; });
  });

  function linePrefix(line) {
    var m = /^\[([^\]]*)\]/.exec(line);
    return m ? m[1].trim() : "";
  }

  function visible(batch) {
    var term = search.value.toLowerCase();
    var job = jobSel.value;
    return batch.filter(function (l) {
      if (job && linePrefix(l) !== job) return false;
      return !(onlyMatches.checked && term && l.toLowerCase().indexOf(term) < 0);
    });
  }

  function appendLines(frag, batch) {
    var term = search.value.toLowerCase();
    batch.forEach(function (l) {
      var low = l.toLowerCase();
      var from = 0;
      var at = term ? low.indexOf(term) : -1;
      while (at >= 0) {
        frag.appendChild(document.createTextNode(l.slice(from, at)));
        frag.appendChild(h("mark", null, l.slice(at, at + term.length)));
        from = at + term.length;
        at = low.indexOf(term, from);
      }
      frag.appendChild(document.createTextNode(l.slice(from) + "\n"));
    });
  }

  function updateCount() {
    count.textContent = lines.length ? shownCount + " / " + lines.length + " lines" : note;
    if (follow.checked) logEl.scrollTop = logEl.scrollHeight;
  }

  function renderLog() {
    var shown = visible(lines);
    var cut = Math.max(0, shown.length - MAX_LINES);
    var frag = document.createDocumentFragment();
    if (cut) frag.appendChild(document.createTextNode("... " + cut + " earlier lines hidden, use the filter ...\n"));
    appendLines(frag, shown.slice(cut));
    logEl.replaceChildren(frag);
    shownCount = shown.length;
    rendered = shown.length - cut;
    updateCount();
  }

  function addLines(fresh) {
    fresh.forEach(function (l) { lines.push(l); });
    var shown = visible(fresh);
    // Let the view grow to twice the cap before rebuilding, so a long live log is not rebuilt on every poll.
    if (rendered + shown.length > MAX_LINES * 2) return renderLog();
    var frag = document.createDocumentFragment();
    appendLines(frag, shown);
    logEl.appendChild(frag);
    shownCount += shown.length;
    rendered += shown.length;
    updateCount();
  }

  function renderDetail(run) {
    rerunBtn.disabled = run.status === "running";
    var items = [["Status", badge(run.status)], ["Repository", run.repo_name], ["Path", run.repo_path],
      ["Branch", run.git_branch || "-"], ["Commit", run.git_commit || "-"], ["Command", cmdText(run)],
      ["Started", fmtTime(run.started_at)], ["Finished", fmtTime(run.finished_at)],
      ["Duration", fmtDur(runMs(run))], ["Exit code", run.exit_code == null ? "-" : run.exit_code], ["Run ID", run.id]];
    summary.replaceChildren.apply(summary, items.map(function (it) {
      return h("div", null, h("dt", null, it[0]), h("dd", null, it[1]));
    }));
    jobsBox.replaceChildren();
    if (!run.jobs.length) jobsBox.appendChild(h("div", { class: "empty" }, "No jobs parsed yet"));
    run.jobs.forEach(function (job) {
      var key = job.workflow + "/" + job.name;
      var d = h("details", { class: "job", open: openJobs[key] !== undefined ? openJobs[key] : job.status !== "success",
        ontoggle: function () { openJobs[key] = d.open; } },
        h("summary", null, badge(job.status), h("strong", null, job.name), h("span", { class: "muted" }, job.workflow),
          h("span", { class: "spacer" }), h("span", { class: "muted" }, fmtDur(job.duration_ms))));
      job.steps.forEach(function (s) {
        d.appendChild(h("div", { class: "step" }, badge(s.status), h("span", { class: "name" }, s.name),
          h("span", { class: "muted" }, fmtDur(s.duration_ms))));
      });
      jobsBox.appendChild(d);
    });
    var names = run.jobs.map(function (j) { return j.workflow + "/" + j.name; });
    if (names.join("|") !== knownJobs) {
      knownJobs = names.join("|");
      var keep = jobSel.value;
      jobSel.replaceChildren(h("option", { value: "" }, "All jobs"));
      names.forEach(function (n) { jobSel.appendChild(h("option", { value: n, selected: n === keep }, n)); });
    }
  }

  // Fetch chunks back to back until caught up. A running log can keep growing, so a small chunk ends the round.
  function drain(fresh) {
    return api("/api/runs/" + id + "/log?offset=" + offset).then(function (res) {
      var advance = res.offset - offset;
      offset = res.offset;
      if (res.text) {
        var chunk = res.text.split("\n");
        if (chunk[chunk.length - 1] === "") chunk.pop();
        chunk.forEach(function (l) { fresh.push(l); });
        if (!lines.length) { note = "Loading log... " + fresh.length + " lines"; updateCount(); }
      }
      var more = advance > 0 && (res.status !== "running" || advance > 1000000);
      return more && logEl.isConnected ? drain(fresh) : fresh;
    });
  }

  // The next poll is scheduled only after this one ends: overlapping polls would read the same offset twice.
  function poll() {
    var running;
    return api("/api/runs/" + id).then(function (run) {
      if (!logEl.isConnected) return [];
      running = run.status === "running";
      renderDetail(run);
      return drain([]);
    }).then(function (fresh) {
      if (!logEl.isConnected) return;
      note = running ? "Waiting for output..." : "No log output";
      if (fresh.length) addLines(fresh); else updateCount();
      if (running) timer = setTimeout(poll, 1500);
    }).catch(function (e) {
      if (!logEl.isConnected) return;
      note = "Could not load log";
      updateCount();
      toast(e.message);
    });
  }

  search.addEventListener("input", renderLog);
  jobSel.addEventListener("change", renderLog);
  onlyMatches.addEventListener("change", renderLog);
  app.replaceChildren(
    h("a", { class: "back", href: "#/" }, "Back to runs"),
    h("div", { class: "toolbar" }, h("span", { class: "grow" }), rerunBtn),
    h("div", { class: "card" }, summary),
    h("h2", null, "Jobs and steps"), jobsBox,
    h("h2", null, "Log"),
    h("div", { class: "card" },
      h("div", { class: "logbar" }, search, jobSel, h("label", null, onlyMatches, "Only matching lines"),
        h("label", null, follow, "Follow"), h("span", { class: "grow" }), count),
      logEl));
  poll();
}

function route() {
  var m = /^#\/run\/([0-9]{8}-[0-9]{6}-[0-9a-f]{6})$/.exec(location.hash);
  if (m) renderRun(m[1]); else renderList();
}
window.addEventListener("hashchange", route);
route();
