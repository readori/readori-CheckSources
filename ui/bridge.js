"use strict";

/*
 * The only file that talks to Python.  `RV.bridge` is `window.pywebview.api` when the page runs inside the desktop
 * window.  Opened in a normal browser with `?mock=1` in the address it loads the development fake `dev/mock.js`
 * (not part of a release build).  Without either, the page says that it cannot reach the program.
 *
 * ============================================================================================================
 *  CONTRACT FOR THE PYTHON SIDE (phase 2)
 * ============================================================================================================
 * Every method returns a promise.  Python returns plain JSON.  A failure that the user should read is returned as
 * {"error": "<Chinese sentence>"} (never raise for expected problems).
 *
 * info() -> {version, appRules, maker: bool, outputDir, defaultWorkers}
 *     maker: validator/source_maker*.py are shipped (same test as workbench_maker_page.available()).
 *     defaultWorkers: min(20, max(8, cpu_count * 2)), as the classic window does.
 * settings_get() -> {theme: "system"|"light"|"dark", navCollapsed: bool, logOpen: bool, outputDir: str,
 *                    recent: [Input & {at: ISO str}], preset: "fast"|"standard"|"careful"|"custom",
 *                    options: {...batch options} }                    (all keys optional; stored in one local JSON)
 * settings_set(patch) -> {}                                           (shallow merge; never stores source content)
 *
 * Input = {path, kind: "file"|"folder", name, count, size}            count = sources found, size = bytes
 * pick_input(kind: "file"|"folder") -> Input | null                   native dialog; null = closed
 * inspect_input(path) -> Input | {error}                              used for "recent" entries
 * pick_output() -> str | null                                         folder dialog
 * pick_save(default_name) -> str | null                               save dialog (export of the workbench)
 * save_text(default_name, text) -> str | null                         save dialog + write UTF-8 (log, made source)
 * copy_text(text) -> {}                                               system clipboard
 * open_folder(path) -> {} | {error}                                   only the current run or a listed history run
 *
 * batch_start({input, outputDir, options}) -> {runDir} | {error}
 *     options = {workers, rounds, minPass, quickTimeout, sourceTimeout, idleTimeout, limit}
 *     Python builds the same command line as ValidatorApp._start (run_YYYYmmdd_HHMMSS, --no-mirror, --limit only
 *     when > 0) and starts the CLI child.
 * batch_stop() -> {}                                                  terminate the child
 * report_load(runDir) -> {runDir, report} | {error}                   report = validation_report.json as written
 * history_list(outputDir) -> [{runDir, name, startedAt, inputName, total, passed, complete}]
 *     run_* folders, newest first.  total = summary.uniqueSourceGroups, passed = summary.sourceGroupsPassed,
 *     inputName = file name of summary.inputFiles[0]; complete = false when the report is missing.
 *
 * rpc_send(id, method, params) -> {} | {error}
 *     Writes {"id","method","params"} to the `source_validator_cli.py rpc` child (starts it when needed).  The page
 *     chooses the ids.  Frames come back through poll().  Protocol: validator/workbench_cli.py, RpcServer.
 * rpc_restart() -> {}                                                 kill the child, start a fresh one
 * made_store(text) -> str | {error}                                   maker only: working copy under the temp folder
 * verify_open() -> {} | {error}       maker only: the user asks for the browser window on the blocked request
 * verify_continue() -> {} | {error}   maker only: the user is done; the window is hidden and the run goes on
 *     Offered only for a ``make`` job after its ``make.verify`` event {url, code, message, attempt}; the window
 *     being closed by the user arrives as {ch: "app", type: "verify_closed"} and ends the run.
 *
 * repair_plan(runDir, input, only) -> {total, groups:[{id,label,action,count,names}], skipped:[{..,reason}]}
 * repair_start(runDir, input, groups, only) / repair_resume(dir) / repair_verify(dir, index) -> {dir} | {error}
 *     repair_verify: one source that waits for the user; its verification uses verify_open / verify_continue.
 * repair_view(dir) -> {dir, items, counts, total, notes, labels, running};  repair_stop() -> {}
 * repair_select(dir, indexes) -> view;  repair_save(dir, "repaired"|"merged") -> path | null | {error}
 * repair_write(dir) / repair_restore(dir) -> view: changed records into the user's file(s), or back out of them.
 * repair_forget(dir) -> view: after a restore found a file gone, stop trying for that file.  Writes nothing into any
 *     file of the user's; files that are still there stay restorable, and nothing is written by itself afterwards.
 *     view.writeback = {old, restored, restoreIncomplete, dropped, canGiveUp, files:[{name,count,backup}], edited:[name], problems:[{name,reason}],
 *                       canRestore, canRetry}
 *
 * mark_unsaved(place, on) -> {}   place ("maker" | "workbench") has rule changes that were not saved or copied yet;
 *                                 closing the window then asks first.  Use RV.unsaved(), it only reports changes.
 *
 * poll() -> [event, ...]        called every 120 ms; returns and clears what arrived since the last call
 *     {ch: "batch", type: "line", line}          one raw stdout/stderr line of the batch CLI (the page parses it)
 *     {ch: "batch", type: "exit", code}
 *     {ch: "rpc",   type: "msg",  message}       one decoded rpc frame: {id,result|error|event|done}
 *     {ch: "rpc",   type: "stderr", line}
 *     {ch: "rpc",   type: "exit", code}
 *     {ch: "repair", type: "event"|"done"|"exit", dir, event | status, message}
 *     {ch: "app",   type: "drop", input: Input}  a file/folder was dropped on the window (the page itself never sees
 *                                                the path; register the drop handler with pywebview's DOM events)
 * Closing the window while a batch or rpc job runs, or with unsaved rule changes: Python asks for confirmation itself (confirm_close).
 */
(function () {
  const RV = (window.RV = window.RV || {});
  const METHODS = [
    "info", "settings_get", "settings_set", "pick_input", "inspect_input", "pick_output", "pick_save", "save_text",
    "copy_text", "open_folder", "batch_start", "batch_stop", "report_load", "history_list", "rpc_send",
    "rpc_restart", "made_store", "verify_open", "verify_continue", "poll", "repair_plan", "repair_start",
    "repair_view", "repair_resume", "repair_verify", "repair_stop", "repair_select", "repair_save",
    "repair_write", "repair_restore", "repair_forget", "mark_unsaved",
  ];

  function wrap(api) {
    const out = {};
    METHODS.forEach((name) => {
      out[name] = (...args) => (api[name] ? api[name](...args) : Promise.resolve({ error: "这个版本不支持该操作" }));
    });
    return out;
  }

  RV.bridgeMethods = METHODS;

  RV.connect = function connect() {
    return new Promise((resolve, reject) => {
      const useNative = () => {
        RV.bridge = wrap(window.pywebview.api);
        resolve(RV.bridge);
      };
      if (window.pywebview && window.pywebview.api && window.pywebview.api.info) {
        useNative();
        return;
      }
      if (new URLSearchParams(location.search).has("mock")) {
        const script = document.createElement("script");
        script.src = "dev/mock.js";
        script.onload = () => {
          RV.bridge = wrap(window.RVMock.api);
          resolve(RV.bridge);
        };
        script.onerror = () => reject(new Error("没有找到演示数据"));
        document.head.appendChild(script);
        return;
      }
      const timer = setTimeout(() => reject(new Error("没有连上本机程序，请从 Readori 书源验证工具启动")), 8000);
      window.addEventListener("pywebviewready", () => {
        clearTimeout(timer);
        useNative();
      }, { once: true });
    });
  };
})();
