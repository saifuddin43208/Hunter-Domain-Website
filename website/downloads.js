/* Hunter Domain public Downloads page. Uses the existing api-config.js setting. */
(function () {
  "use strict";
  var apiBase = window.HD_API_BASE
    ? window.HD_API_BASE.replace(/\/+$/, "") + "/domain"
    : "";

  function projectAssetUrl(project, kind) {
    if (!apiBase || !project || !project.id) return "";
    return apiBase + "/downloads/" + encodeURIComponent(project.id) + "/" + kind;
  }
  var loadedAt = 0;
  var loading = false;
  var DOWNLOADS_CACHE_KEY = "hd:public-api:v1:/downloads";
  function readCachedDownloads() {
    try {
      var saved = JSON.parse(localStorage.getItem(DOWNLOADS_CACHE_KEY) || "null");
      return saved && Array.isArray(saved.items) && Number.isFinite(saved.at) ? saved : null;
    } catch (_) { return null; }
  }
  function saveCachedDownloads(items) {
    try { localStorage.setItem(DOWNLOADS_CACHE_KEY, JSON.stringify({ at: Date.now(), items: items })); }
    catch (_) {}
  }

  function el(tag, className, text) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  }

  function note(host, message) {
    host.replaceChildren(el("div", "empty", message));
  }

  function render(host, projects) {
    if (!projects.length) {
      note(host, "No downloads have been published yet.");
      return;
    }
    host.replaceChildren.apply(host, projects.map(function (project) {
      var card = el("article", "download-card");
      var head = el("div", "download-head");
      var logo;
      var logoProxyUrl = project.logo_url || projectAssetUrl(project, "logo");
      if (logoProxyUrl) {
        logo = el("img", "download-logo");
        logo.src = logoProxyUrl;
        logo.alt = project.title + " logo";
        logo.loading = "lazy";
        logo.referrerPolicy = "no-referrer";
        logo.addEventListener("error", function () {
          var fallback = el("div", "download-logo download-logo-fallback", "HD");
          fallback.setAttribute("aria-label", "Project logo unavailable");
          logo.replaceWith(fallback);
        }, { once: true });
      } else {
        logo = el("div", "download-logo");
        logo.setAttribute("aria-hidden", "true");
      }
      var title = el("div");
      title.append(
        el("h2", "", project.title),
        el("div", "download-meta", "Version " + project.version),
        el("span", "download-status", project.status)
      );
      head.append(logo, title);
      card.append(head);
      if (project.description) card.append(el("p", "download-description", project.description));

      var actions = el("div", "download-actions");
      if (project.video_url) {
        var video = el("a", "download-action", "Watch showcase");
        video.href = project.video_url;
        video.target = "_blank";
        video.rel = "noopener noreferrer";
        video.dataset.nudge = "right";
        actions.append(video);
      }
      var downloadProxyUrl = project.download_url || projectAssetUrl(project, "file");
      var available = project.status !== "Discontinued" && !!downloadProxyUrl;
      var signedIn = !!window.HD_ACCOUNT;
      var download = el(signedIn ? "a" : "button", "download-action primary",
        project.status === "Discontinued" ? "Discontinued" : (!available ? "Download unavailable" : (signedIn ? "Download" : "Sign in to download")));
      if (available && signedIn) {
        download.href = downloadProxyUrl;
        download.dataset.nudge = "down";
        download.setAttribute("download", project.file_name || (project.slug + "-" + project.version));
        download.setAttribute("aria-label", "Download " + project.title + " version " + project.version);
      } else if (available && !signedIn) {
        download.type = "button";
        download.dataset.nudge = "right";
        download.addEventListener("click", function () { location.href = "/sign-in"; });
        download.setAttribute("aria-label", "Sign in with Discord to download " + project.title);
      } else {
        if (download.tagName === "A") download.href = "#";
        download.disabled = true;
        download.setAttribute("aria-disabled", "true");
        download.setAttribute("aria-label", project.status === "Discontinued" ? "This project is discontinued" : "Download is unavailable");
      }
      actions.append(download);
      card.append(actions);

      var logs = Array.isArray(project.changelogs) ? project.changelogs : [];
      var details = el("details", "download-changelog");
      details.append(el("summary", "", "View change-log (" + logs.length + ")"));
      if (logs.length) {
        logs.forEach(function (entry) {
          var item = el("div", "download-log");
          item.append(
            el("b", "", "Version " + entry.version),
            el("time", "", entry.release_date),
            el("p", "", entry.notes)
          );
          details.append(item);
        });
      } else {
        details.append(el("p", "download-meta", "No published change-log entries yet."));
      }
      card.append(details);
      return card;
    }));
  }

  function load(force) {
    var host = document.getElementById("downloadsList");
    if (!host) return;
    if (loading) { if (force) host.dataset.reloadAfterCurrent = "1"; return; }
    if (!force && Date.now() - loadedAt < 30000 && host.childElementCount) return;

    var cached = readCachedDownloads();
    if (cached) {
      // Re-render from cache on force-refresh too, so account-specific actions
      // (for example, Download vs Sign in) reflect the latest signed-in state.
      render(host, cached.items);
      host.dataset.hadCachedData = "true";
      loadedAt = cached.at;
    }
    if (!apiBase) {
      if (!cached) note(host, "Downloads are not configured right now.");
      return;
    }

    loading = true;
    if (!cached && !host.childElementCount) {
      host.innerHTML = '<div class="download-card"><span class="skeleton skeleton-line wide"></span><span class="skeleton skeleton-line mid"></span><span class="skeleton skeleton-line short"></span></div><div class="download-card"><span class="skeleton skeleton-line wide"></span><span class="skeleton skeleton-line mid"></span></div>';
    }
    fetch(apiBase + "/downloads", { credentials: "include", cache: "no-store" })
      .then(function (response) {
        return response.json().then(function (body) {
          if (!response.ok) throw new Error(body.error || "HTTP " + response.status);
          if (!body || !Array.isArray(body.items)) throw new Error("Invalid downloads response.");
          return body;
        });
      })
      .then(function (body) {
        render(host, body.items);
        saveCachedDownloads(body.items);
        host.dataset.hadCachedData = "true";
        loadedAt = Date.now();
      })
      .catch(function () {
        if (!cached) note(host, "Downloads are unavailable right now. Please try again later.");
        // Leave the last successful render untouched during a temporary outage.
      })
      .then(function () {
        loading = false;
        if (host.dataset.reloadAfterCurrent === "1") {
          delete host.dataset.reloadAfterCurrent;
          load(true);
        }
      });
  }

  window.HDDownloads = { load: load };
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", function () {
      if (location.hash.slice(1).split("-")[0] === "downloads") load(true);
    });
  } else if (location.hash.slice(1).split("-")[0] === "downloads") {
    load(true);
  }
})();
