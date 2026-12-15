#!/usr/bin/env python3
"""Apply Hunter Domain Downloads feature to an existing repository checkout.

Run from the repository root (the folder containing bot/ and website/):
    python apply_downloads_patch.py
The script creates .bak copies before modifying files.
"""
from pathlib import Path
import shutil
import sys

ROOT = Path.cwd()
BOT = ROOT / "bot"
WEB = ROOT / "website"


def read(path: Path) -> str:
    if not path.is_file():
        raise FileNotFoundError(f"Required file not found: {path.relative_to(ROOT)}")
    return path.read_text(encoding="utf-8")


def write_backup(path: Path, text: str) -> None:
    backup = path.with_suffix(path.suffix + ".before-downloads.bak")
    if not backup.exists():
        shutil.copy2(path, backup)
    path.write_text(text, encoding="utf-8", newline="")


def replace_once(source: str, old: str, new: str, label: str) -> str:
    count = source.count(old)
    if count != 1:
        raise RuntimeError(f"Expected exactly one anchor for {label}; found {count}. No changes have been written yet.")
    return source.replace(old, new, 1)


def patch_bot() -> None:
    domain = BOT / "hunter_domain.py"
    source = read(domain)
    if "import downloads_feature" not in source:
        source = replace_once(source, "import docs_core\n", "import docs_core\nimport downloads_feature\n", "hunter_domain import")
    if "downloads_feature.init(db, _admin_id, _admin_error)" not in source:
        source = replace_once(source, "    docs_core.init(db)\n", "    docs_core.init(db)\n    downloads_feature.init(db, _admin_id, _admin_error)\n", "feature database initialization")
    if "downloads_feature.routes(app)" not in source:
        source = replace_once(
            source,
            "    app.router.add_route('OPTIONS', '/domain/{tail:.*}', lambda r: web.Response(status=204))\n",
            "    downloads_feature.routes(app)\n    app.router.add_route('OPTIONS', '/domain/{tail:.*}', lambda r: web.Response(status=204))\n",
            "feature route registration",
        )
    write_backup(domain, source)

    main = BOT / "main.py"
    source = read(main)
    if "client_max_size=128*1024" in source:
        source = replace_once(
            source,
            "    app = web.Application(client_max_size=128*1024)\n",
            "    # Allow multipart uploads up to 512 MiB plus the project logo and form overhead.\n"
            "    upload_limit = int(os.getenv('DOMAIN_UPLOAD_MAX_BYTES', '550502400'))\n"
            "    app = web.Application(client_max_size=upload_limit)\n",
            "HTTP upload body-size limit",
        )
    elif "client_max_size=550 * 1024 * 1024" not in source:
        raise RuntimeError("Could not locate the HTTP application upload limit in bot/main.py")
    write_backup(main, source)

    req = BOT / "requirements.txt"
    source = read(req)
    if "boto3" not in source:
        source = source.rstrip() + "\nboto3>=1.34,<2\n"
    write_backup(req, source)

    feature_source = Path(__file__).parent / "bot" / "downloads_feature.py"
    if not feature_source.is_file():
        raise FileNotFoundError("The patch package is missing bot/downloads_feature.py")
    shutil.copy2(feature_source, BOT / "downloads_feature.py")

    env_example = Path(__file__).parent / "bot" / ".env.downloads.example"
    if env_example.is_file():
        shutil.copy2(env_example, BOT / ".env.downloads.example")


def admin_page_markup() -> str:
    return '''
    <section class="page" data-page="control-downloads" hidden>
      <h1>Downloads</h1><p class="sub">Manage releases, uploaded files and each project's change-log.</p>
      <div class="msg" data-msg role="status"></div>
      <form class="card rv" id="downloadForm" enctype="multipart/form-data">
        <h2 id="downloadFormTitle">Project release</h2>
        <input type="hidden" id="downloadId">
        <label for="downloadTitle">Project title</label><input id="downloadTitle" required maxlength="100" placeholder="Hunter External">
        <div class="two"><div><label for="downloadVersion">Version</label><input id="downloadVersion" required maxlength="32" placeholder="1.0.0"></div>
          <div><label for="downloadStatus">Status</label><select id="downloadStatus"><option>Up to Date</option><option>Outdated</option><option>Updating</option><option>Discontinued</option></select></div></div>
        <label for="downloadDescription">Description</label><textarea id="downloadDescription" maxlength="2000" placeholder="Describe this release..."></textarea>
        <label for="downloadVideo">Showcase video (YouTube URL)</label><input id="downloadVideo" type="url" placeholder="https://youtu.be/...">
        <div class="two">
          <div><label for="downloadLogo">Project logo (PNG, JPG, GIF or WebP; max 5 MiB)</label><input id="downloadLogo" type="file" accept="image/png,image/jpeg,image/gif,image/webp" required></div>
          <div><label for="downloadFile">Main release file (max 512 MiB)</label><input id="downloadFile" type="file" required></div>
        </div>
        <label for="downloadPublished">Visibility</label><select id="downloadPublished"><option value="true">Published — public</option><option value="false">Draft — admin only</option></select>
        <div class="acts"><button class="btn" type="submit">Save project</button><button type="button" class="btn" id="downloadClear">New project</button></div>
        <p class="sub" style="font-size:.78rem">When editing, leave a file input empty to keep the existing upload. Replacing a release file does not erase its change-log.</p>
      </form>
      <h2 class="sh">Saved projects</h2><div id="downloadList"></div>
      <h2 class="sh">Change-log entry</h2>
      <form class="card rv" id="changelogForm">
        <input type="hidden" id="changelogId">
        <label for="changeProject">Project</label><select id="changeProject" required></select>
        <div class="two"><div><label for="changeVersion">Version</label><input id="changeVersion" required maxlength="32" placeholder="1.0.1"></div>
          <div><label for="changeDate">Release date</label><input id="changeDate" type="date" required></div></div>
        <label for="changeNotes">Update notes</label><textarea id="changeNotes" required maxlength="8000" placeholder="Write the changes in this release..."></textarea>
        <label for="changePublished">Visibility</label><select id="changePublished"><option value="true">Published — public</option><option value="false">Draft — admin only</option></select>
        <div class="acts"><button class="btn" type="submit">Save change-log entry</button><button type="button" class="btn" id="changeClear">New entry</button></div>
      </form>
      <h2 class="sh">Saved change-log entries</h2><div id="changelogList"></div>
    </section>
'''


def patch_admin() -> None:
    path = WEB / "admin.html"
    source = read(path)
    source = replace_once(
        source,
        '<div class="dsubs" id="ctlSub"><div class="dsi"><a href="#control-documentation" data-s="documentation">Documentation</a><a href="#control-links" data-s="links">Links</a></div></div>',
        '<div class="dsubs" id="ctlSub"><div class="dsi"><a href="#control-documentation" data-s="documentation">Documentation</a><a href="#control-links" data-s="links">Links</a><a href="#control-downloads" data-s="downloads">Downloads</a></div></div>',
        "admin Control Panel submenu",
    )
    source = replace_once(
        source,
        '    <section class="page" data-page="reviews" hidden>\n',
        admin_page_markup() + '\n    <section class="page" data-page="reviews" hidden>\n',
        "admin Downloads page insertion",
    )
    source = replace_once(
        source,
        "</style>",
        "#downloadForm textarea,#changelogForm textarea{min-height:110px}\n"
        "#downloadForm input[type=file]{font-size:.82rem;padding:9px}\n</style>",
        "admin Downloads form styles",
    )
    source = replace_once(
        source,
        'function parts(){var h=location.hash.slice(1);\n  if(h==="reviews")return["reviews"];\n  if(h==="control-links")return["control","links"];\n  if(h.split("-")[0]==="control")return["control","documentation"];\n  return["overview"]}',
        'function parts(){var h=location.hash.slice(1);\n  if(h==="reviews")return["reviews"];\n  if(h.indexOf("control-")===0)return["control",h.slice(8)];\n  return["overview"]}',
        "admin route parser",
    )
    source = replace_once(
        source,
        'var names={overview:"Overview","control-documentation":"Documentation","control-links":"Links",reviews:"Reviews"};',
        'var names={overview:"Overview","control-documentation":"Documentation","control-links":"Links","control-downloads":"Downloads",reviews:"Reviews"};',
        "admin route labels",
    )
    source = replace_once(
        source,
        'var headers={};if(token)headers.Authorization="Bearer "+token;if(options.body)headers["Content-Type"]="application/json";',
        'var headers={};if(token)headers.Authorization="Bearer "+token;if(options.body&&!(window.FormData&&options.body instanceof FormData))headers["Content-Type"]="application/json";',
        "FormData request headers",
    )
    source = replace_once(
        source,
        'function refresh(){return request("/admin/data").then(function(d){data=d;show(true);route();render()})\n  .catch(function(e){if(lost(e))return;if(!data){show(false);loginSay(e.message,true)}else say(e.message,true)})}',
        'function refresh(){return request("/admin/data").then(function(d){return request("/admin/downloads").then(function(x){d.downloads=x.downloads||[];d.changelogs=x.changelogs||[];return d})}).then(function(d){data=d;show(true);route();render()})\n  .catch(function(e){if(lost(e))return;if(!data){show(false);loginSay(e.message,true)}else say(e.message,true)})}',
        "admin refresh Downloads data",
    )
    source = replace_once(
        source,
        '["Categories",data.categories],["Articles",data.articles],["Links",data.links],["Reviews",data.reviews]',
        '["Categories",data.categories],["Articles",data.articles],["Links",data.links],["Downloads",data.downloads||[]],["Reviews",data.reviews]',
        "admin overview download count",
    )
    review_render = '''  list($("#rvList"),data.reviews.map(function(r){var c=el("div","card"),h=el("div"),n=Math.max(0,Math.min(5,Math.round(r.rating)||0));
    var st=el("span","star","★".repeat(n)+"☆".repeat(5-n));st.setAttribute("aria-label",n+" out of 5");
    h.append(el("b","",r.name+" "),st);if(r.created_at)h.append(el("small","","  "+new Date(r.created_at*1000).toLocaleDateString()));
    c.append(h,el("p","",r.body));return c}),"No reviews yet.")}'''
    render_extra = '''  list($("#rvList"),data.reviews.map(function(r){var c=el("div","card"),h=el("div"),n=Math.max(0,Math.min(5,Math.round(r.rating)||0));
    var st=el("span","star","★".repeat(n)+"☆".repeat(5-n));st.setAttribute("aria-label",n+" out of 5");
    h.append(el("b","",r.name+" "),st);if(r.created_at)h.append(el("small","","  "+new Date(r.created_at*1000).toLocaleDateString()));
    c.append(h,el("p","",r.body));return c}),"No reviews yet.");
  var projects=data.downloads||[],logs=data.changelogs||[];
  list($("#downloadList"),projects.map(function(d){return row(d.title,d.version+" · "+d.status+" · "+(d.published?"published":"draft"),[
    button("Edit",function(){editDownload(d)}),
    button(d.published?"Unpublish":"Publish",function(){toggleDownload(d,!d.published)}),
    button("Delete",function(){if(confirm("Delete this project and all of its change-log entries?"))remove("/admin/download/"+d.id)})])}),"No projects yet.");
  var projectSelect=$("#changeProject"),previous=projectSelect.value;
  projectSelect.replaceChildren.apply(projectSelect,projects.map(function(d){var option=el("option","",d.title);option.value=d.id;return option}));
  if(projects.some(function(d){return String(d.id)===previous}))projectSelect.value=previous;
  list($("#changelogList"),logs.map(function(x){return row(x.project_title+" · "+x.version,x.release_date+" · "+(x.published?"published":"draft"),[
    button("Edit",function(){editChangelog(x)}),
    button(x.published?"Unpublish":"Publish",function(){toggleChangelog(x,!x.published)}),
    button("Delete",function(){if(confirm("Delete this change-log entry?"))remove("/admin/changelog/"+x.id)})])}),"No change-log entries yet.")}'''
    source = replace_once(source, review_render, render_extra, "admin Downloads render section")
    handlers = r'''
function clearDownloadForm(){
  $("#downloadForm").reset();$("#downloadId").value="";
  $("#downloadLogo").required=true;$("#downloadFile").required=true;
  $("#downloadFormTitle").textContent="Project release";
}
function editDownload(d){
  $("#downloadId").value=d.id;$("#downloadTitle").value=d.title;
  $("#downloadVersion").value=d.version;$("#downloadStatus").value=d.status;
  $("#downloadDescription").value=d.description||"";$("#downloadVideo").value=d.video_url||"";
  $("#downloadPublished").value=String(!!d.published);
  $("#downloadLogo").value="";$("#downloadFile").value="";
  $("#downloadLogo").required=false;$("#downloadFile").required=false;
  $("#downloadFormTitle").textContent="Edit "+d.title;editTo($("#downloadForm"));
}
function clearChangelogForm(){
  $("#changelogForm").reset();$("#changelogId").value="";
  $("#changeDate").value=new Date().toISOString().slice(0,10);
}
function editChangelog(x){
  $("#changelogId").value=x.id;$("#changeProject").value=String(x.download_id);
  $("#changeVersion").value=x.version;$("#changeDate").value=x.release_date;
  $("#changeNotes").value=x.notes;$("#changePublished").value=String(!!x.published);
  editTo($("#changelogForm"));
}
function projectFormData(d,published){
  var form=new FormData();form.append("id",String(d.id));form.append("title",d.title);
  form.append("version",d.version);form.append("description",d.description||"");
  form.append("video_url",d.video_url||"");form.append("status",d.status);
  form.append("published",String(published));return form;
}
function toggleDownload(d,published){
  request("/admin/download",{method:"POST",body:projectFormData(d,published)})
    .then(function(){return refresh().then(function(){say(published?"Project published.":"Project unpublished.")})}).catch(fail);
}
function toggleChangelog(x,published){
  save("/admin/changelog",{id:x.id,download_id:x.download_id,version:x.version,
    release_date:x.release_date,notes:x.notes,published:published},function(){});
}
$("#downloadClear").onclick=clearDownloadForm;
$("#changeClear").onclick=clearChangelogForm;
$("#downloadForm").onsubmit=function(event){
  event.preventDefault();
  var id=$("#downloadId").value;
  if(!id&&(!$("#downloadLogo").files.length||!$("#downloadFile").files.length)){
    say("Choose both a project logo and a release file.",true);return;
  }
  var form=new FormData();form.append("id",id);form.append("title",$("#downloadTitle").value.trim());
  form.append("version",$("#downloadVersion").value.trim());
  form.append("description",$("#downloadDescription").value);
  form.append("video_url",$("#downloadVideo").value.trim());
  form.append("status",$("#downloadStatus").value);
  form.append("published",$("#downloadPublished").value);
  if($("#downloadLogo").files[0])form.append("logo",$("#downloadLogo").files[0]);
  if($("#downloadFile").files[0])form.append("file",$("#downloadFile").files[0]);
  var submit=$("#downloadForm button[type=submit]");submit.disabled=true;
  request("/admin/download",{method:"POST",body:form}).then(function(){
    clearDownloadForm();return refresh().then(function(){say("Project saved.")});
  }).catch(fail).then(function(){submit.disabled=false;});
};
$("#changelogForm").onsubmit=function(event){
  event.preventDefault();
  save("/admin/changelog",{id:$("#changelogId").value||null,
    download_id:Number($("#changeProject").value),version:$("#changeVersion").value.trim(),
    release_date:$("#changeDate").value,notes:$("#changeNotes").value,
    published:$("#changePublished").value==="true"},clearChangelogForm);
};
'''
    source = replace_once(
        source,
        '$("#linkForm").onsubmit=function(e){e.preventDefault();save("/admin/link",{name:$("#linkName").value,url:$("#linkUrl").value,description:$("#linkDesc").value},function(){$("#linkForm").reset()})};',
        '$("#linkForm").onsubmit=function(e){e.preventDefault();save("/admin/link",{name:$("#linkName").value,url:$("#linkUrl").value,description:$("#linkDesc").value},function(){$("#linkForm").reset()})};\n' + handlers,
        "admin Downloads form handlers",
    )
    source = replace_once(source, 'if(token){document.body.classList.add("out");refresh()}else show(false);',
                          'clearChangelogForm();\nif(token){document.body.classList.add("out");refresh()}else show(false);',
                          "initial change-log date")
    write_backup(path, source)


def patch_public() -> None:
    path = WEB / "index.html"
    source = read(path)
    placeholder = '''  <section class="page" data-page="downloads" hidden>
    <h1>Downloads</h1><p class="sub">Project releases.</p>
    <div class="empty"><b>No downloads published</b>Entries appear here after they are added through the backend.</div>
  </section>'''
    replacement = '''  <section class="page" data-page="downloads" hidden>
    <h1>Downloads</h1><p class="sub">Official project releases and update history.</p>
    <div id="downloadsList" class="download-grid"></div>
  </section>'''
    source = replace_once(source, placeholder, replacement, "public Downloads placeholder")
    source = replace_once(
        source,
        'function onRoute(){dcSide();var h=location.hash.slice(1).split("-")[0];if(h==="reviews")loadReviews();if(h==="statistics")loadStats();if(h==="links")loadLinks();if(h==="documentation")loadDocs()}',
        'function onRoute(){dcSide();var h=location.hash.slice(1).split("-")[0];if(h==="reviews")loadReviews();if(h==="statistics")loadStats();if(h==="downloads"&&window.HDDownloads)window.HDDownloads.load(true);if(h==="links")loadLinks();if(h==="documentation")loadDocs()}',
        "public Downloads route hook",
    )
    if 'href="downloads.css"' not in source:
        source = replace_once(source, "</head>", '  <link rel="stylesheet" href="downloads.css">\n</head>', "public Downloads stylesheet link")
    if 'src="downloads.js"' not in source:
        source = replace_once(source, "</body>", '  <script src="downloads.js"></script>\n</body>', "public Downloads script")
    write_backup(path, source)

    for asset in ("downloads.css", "downloads.js"):
        bundled = Path(__file__).parent / "website" / asset
        if not bundled.is_file():
            raise FileNotFoundError(f"The patch package is missing website/{asset}")
        shutil.copy2(bundled, WEB / asset)


def main() -> int:
    if not (BOT.is_dir() and WEB.is_dir()):
        print("Run this script from the repository root containing bot/ and website/.", file=sys.stderr)
        return 2
    tracked = [BOT / "hunter_domain.py", BOT / "main.py", BOT / "requirements.txt",
               WEB / "admin.html", WEB / "index.html"]
    snapshots = {}
    for file in tracked:
        snapshots[file] = file.read_bytes() if file.exists() else None
    generated = [BOT / "downloads_feature.py", BOT / ".env.downloads.example",
                 WEB / "downloads.css", WEB / "downloads.js"]
    existed_before = {file: file.exists() for file in generated}
    try:
        # Read all current inputs before editing, then apply the exact-match transformations.
        for file in tracked:
            read(file)
        patch_bot()
        patch_admin()
        patch_public()
        setup_doc = Path(__file__).parent / "DOWNLOADS_SETUP.md"
        if setup_doc.is_file():
            shutil.copy2(setup_doc, ROOT / "DOWNLOADS_SETUP.md")
    except Exception as exc:
        for file, content in snapshots.items():
            if content is not None:
                file.write_bytes(content)
        for file, existed in existed_before.items():
            if not existed and file.exists():
                file.unlink()
        print(f"Patch could not be applied: {exc}", file=sys.stderr)
        print("Original source files were restored.", file=sys.stderr)
        return 1
    print("Downloads feature patched successfully.")
    print("Backups were saved beside the edited source files with .before-downloads.bak suffixes.")
    print("Next: install bot requirements and configure R2 environment variables; see DOWNLOADS_SETUP.md.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
