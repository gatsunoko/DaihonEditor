"""Browser regression checks for switching scripts when the previous JSON cannot be saved."""
import json
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
KEY = "script-editor-project-v1"
PREVIOUS_KEY = "script-editor-previous-project-v1"
HTTP_ORIGIN = "http://127.0.0.1:4173"
EDITOR_ASSETS = {
    "/index.html", "/styles.css", "/app.js", "/mcp/project-edits.js", "/mcp/browser-bridge.js",
}


def script(project_id, title, body):
    return {
        "projectId": project_id,
        "title": title,
        "activeSectionId": "section-1",
        "sections": [{
            "id": "section-1",
            "title": "第一章",
            "lines": [{"id": "line-1", "body": body, "type": "dialogue"}],
        }],
    }


CURRENT = script("outgoing-project", "編集中の台本", "元の本文")
INCOMING = script("incoming-project", "読み込んだ台本", "読み込んだ本文")
EDITED_TITLE = "切り替え前に編集した台本"
EDITED_BODY = "切り替え前に編集した本文"

SETUP = """({key, current, incoming, oldFile, oldPermission, useBackup, usePicker,
              pauseSaveAs, pauseHandleRestore, suppressNativeConfirm, stallFileText, stallIdbOpen,
              stallOutgoingPermission}) => {
    localStorage.setItem(key, JSON.stringify(current));
    window.savedFiles = {};
    window.incomingWriteRequests = 0;
    window.nativePickerCalled = false;
    window.fileTextCalled = false;
    if (stallFileText) {
        const originalText = File.prototype.text;
        File.prototype.text = function() {
            if (this.name !== 'incoming.json') return originalText.call(this);
            window.fileTextCalled = true;
            return new Promise(() => {});
        };
    }
    if (suppressNativeConfirm) {
        window.nativeConfirmCount = 0;
        window.confirm = () => { window.nativeConfirmCount += 1; return false; };
    }

    function fileHandle(name, data, permission) {
        return {
            name,
            kind: 'file',
            isSameEntry: async other => other.name === name,
            queryPermission: async () => {
                if (stallOutgoingPermission && name === 'outgoing.json') {
                    window.outgoingPermissionStarted = true;
                    return new Promise(() => {});
                }
                return permission;
            },
            requestPermission: async () => {
                if (name === 'incoming.json') {
                    window.incomingWriteRequests += 1;
                    return new Promise(() => {});
                }
                throw new DOMException('Write permission was denied', 'NotAllowedError');
            },
            getFile: async () => {
                const contents = data ?? window.savedFiles[name];
                return new File(contents ? [JSON.stringify(contents)] : [], name, {type: 'application/json'});
            },
            createWritable: async () => ({
                write: async blob => { window.savedFiles[name] = JSON.parse(await blob.text()); },
                close: async () => {},
            }),
        };
    }

    const handles = new Map();
    if (oldFile) handles.set('last-json-save-file', fileHandle('outgoing.json', oldFile, oldPermission));
    if (useBackup) handles.set('json-backup-directory', {
        name: 'backups',
        queryPermission: async () => 'granted',
        getFileHandle: async name => {
            if (name.includes('_台本切替前_') && !window.backupStarted) {
                window.backupStarted = true;
                await new Promise(resolve => { window.finishBackup = resolve; });
            }
            return fileHandle(name, null, 'granted');
        },
        async *entries() {},
    });

    Object.defineProperty(window, 'indexedDB', {value: {
        open() {
            const request = {};
            if (stallIdbOpen) return request;
            request.result = {
                close() {},
                transaction() {
                    const transaction = {
                        objectStore() {
                            return {
                                get(key) {
                                    const request = {result: handles.get(key)};
                                    const finish = () => request.onsuccess();
                                    if (pauseHandleRestore && key === 'last-json-save-file') {
                                        window.finishHandleRestore = finish;
                                    } else {
                                        queueMicrotask(finish);
                                    }
                                    return request;
                                },
                                put(handle, key) {
                                    handles.set(key, handle);
                                    queueMicrotask(() => transaction.oncomplete());
                                },
                                delete(key) {
                                    handles.delete(key);
                                    queueMicrotask(() => transaction.oncomplete());
                                },
                            };
                        },
                    };
                    return transaction;
                },
            };
            queueMicrotask(() => request.onsuccess());
            return request;
        },
    }});
    if (usePicker === 'same') {
        window.showOpenFilePicker = async () => [fileHandle('outgoing.json', oldFile, oldPermission)];
    } else if (usePicker === 'reject') {
        window.showOpenFilePicker = async () => {
            window.nativePickerCalled = true;
            throw new DOMException('Picker blocked in this context', 'SecurityError');
        };
    } else {
        window.showOpenFilePicker = usePicker
            ? async () => {
                window.nativePickerCalled = true;
                return [fileHandle('incoming.json', incoming, 'prompt')];
            }
            : undefined;
    }
    if (pauseSaveAs) window.showDirectoryPicker = async () => {
        await new Promise(resolve => { window.finishPickingSaveDirectory = resolve; });
        return {
            getFileHandle: async (name, {create = false} = {}) => {
                if (!create) throw new DOMException('No such file', 'NotFoundError');
                return fileHandle(name, null, 'granted');
            },
        };
    };
}"""


def serve_editor(route):
    path = urlsplit(route.request.url).path
    if path in EDITOR_ASSETS:
        route.fulfill(path=ROOT / path.lstrip("/"))
    else:
        route.abort()


@contextmanager
def open_editor(browser, *, old_file=CURRENT, permission="denied", backup=False, picker=False, http=False,
                pause_save_as=False, pause_handle_restore=False, suppress_native_confirm=False,
                stall_file_text=False, stall_idb_open=False, stall_outgoing_permission=False,
                expected_alerts=0, confirm_answers=()):
    context = browser.new_context(viewport={"width": 1600, "height": 1000})
    try:
        config = {
            "key": KEY,
            "current": CURRENT,
            "incoming": INCOMING,
            "oldFile": old_file,
            "oldPermission": permission,
            "useBackup": backup,
            "usePicker": picker,
            "pauseSaveAs": pause_save_as,
            "pauseHandleRestore": pause_handle_restore,
            "suppressNativeConfirm": suppress_native_confirm,
            "stallFileText": stall_file_text,
            "stallIdbOpen": stall_idb_open,
            "stallOutgoingPermission": stall_outgoing_permission,
        }
        context.add_init_script(f"({SETUP})({json.dumps(config)});")
        page = context.new_page()
        page.set_default_timeout(5000)
        dialogs = []
        downloads = []
        errors = []
        remaining_confirm_answers = iter(confirm_answers)

        def handle_dialog(dialog):
            dialogs.append((dialog.type, dialog.message))
            if dialog.type == "prompt":
                dialog.accept(dialog.default_value)
            elif dialog.type == "confirm" and not next(remaining_confirm_answers, True):
                dialog.dismiss()
            else:
                dialog.accept()

        page.on("dialog", handle_dialog)
        page.on("download", lambda download: downloads.append(download))
        page.on("pageerror", lambda error: errors.append(str(error)))
        if http:
            context.route(f"{HTTP_ORIGIN}/**", serve_editor)
            page.goto(f"{HTTP_ORIGIN}/index.html")
        else:
            page.goto((ROOT / "index.html").as_uri())
        expect(page.locator("#projectTitle")).to_have_value(CURRENT["title"])
        yield page, dialogs, downloads
        assert not errors, errors
        assert sum(kind == "alert" for kind, _ in dialogs) == expected_alerts, dialogs
    finally:
        context.close()


def edit_current(page):
    page.locator("#projectTitle").fill(EDITED_TITLE)
    page.locator(".body-input").fill(EDITED_BODY)


def assert_snapshot(data, body=EDITED_BODY):
    assert data["projectId"] == CURRENT["projectId"], data
    assert data["title"] == EDITED_TITLE, data
    assert data["sections"][0]["lines"][0]["body"] == body, data


def assert_switch(page, title, body):
    expect(page.locator("#projectTitle")).to_have_value(title)
    expect(page.locator(".body-input")).to_have_text(body)
    saved = page.wait_for_function(
        "([key, title]) => { const data = JSON.parse(localStorage.getItem(key)); return data?.title === title && data; }",
        arg=[KEY, title],
    ).json_value()
    assert saved["projectId"] != CURRENT["projectId"], saved
    assert saved["sections"][0]["lines"][0]["body"] == body, saved


def file_input_load(page, source_file=None, *, data=INCOMING):
    with page.expect_file_chooser() as chooser:
        page.locator("#loadJsonButton").click()
    chooser.value.set_files(source_file or {
        "name": "incoming.json",
        "mimeType": "application/json",
        "buffer": json.dumps(data).encode(),
    })


def previous_script(page):
    return page.evaluate("key => JSON.parse(localStorage.getItem(key))", PREVIOUS_KEY)


def check_new_after_denied_save(browser):
    with open_editor(browser) as (page, dialogs, _):
        edit_current(page)
        page.locator("#sectionSearch").fill("第一章")
        with page.expect_download() as downloaded:
            page.locator("#newProjectButton").click()
        assert_switch(page, "無題の台本", "")
        expect(page.locator("#sectionSearch")).to_have_value("")
        assert_snapshot(json.loads(downloaded.value.path().read_text(encoding="utf-8")))
        assert len(dialogs) == 2, dialogs
        assert page.evaluate("window.savedFiles") == {}


def check_fallback_open_and_cancel(browser):
    with open_editor(browser, old_file=INCOMING, permission="granted", http=True) as (page, dialogs, downloads):
        edit_current(page)
        file_input_load(page)
        expect(page.locator("#loadJsonConfirmDialog")).to_be_visible()
        page.keyboard.press("Escape")
        expect(page.locator("#loadJsonConfirmDialog")).not_to_be_visible()
        expect(page.locator("#loadJsonInput")).to_have_value("")
        expect(page.locator("#projectTitle")).to_have_value(EDITED_TITLE)
        file_input_load(page)
        expect(page.locator("#loadJsonConfirmDialog")).to_be_visible()
        page.locator("#loadJsonCancel").click()
        expect(page.locator("#loadJsonConfirmDialog")).not_to_be_visible()
        expect(page.locator("#loadJsonInput")).to_have_value("")
        assert not dialogs, dialogs
        expect(page.locator("#projectTitle")).to_have_value(EDITED_TITLE)
        expect(page.locator(".body-input")).to_have_text(EDITED_BODY)
        assert_snapshot(page.evaluate("key => JSON.parse(localStorage.getItem(key))", KEY))
        assert not downloads
        assert page.evaluate("window.savedFiles") == {}


def check_fallback_open_after_legacy_save(browser):
    legacy_file = {key: value for key, value in CURRENT.items() if key != "projectId"}
    with open_editor(browser, old_file=legacy_file, permission="granted", http=True) as (page, _, _):
        edit_current(page)
        file_input_load(page)
        expect(page.locator("#loadJsonConfirmDialog")).to_be_visible()
        with page.expect_download() as downloaded:
            page.locator("#loadJsonContinue").click()
        assert_switch(page, INCOMING["title"], INCOMING["sections"][0]["lines"][0]["body"])
        assert_snapshot(json.loads(downloaded.value.path().read_text(encoding="utf-8")))
        assert page.evaluate("window.savedFiles") == {}


def check_native_open_with_backup(browser):
    with open_editor(browser, backup=True, picker=True, http=True) as (page, dialogs, downloads):
        edit_current(page)
        page.locator("#loadJsonButton").click()
        page.wait_for_function("window.backupStarted")
        latest_body = "バックアップ処理中に編集した本文"
        page.locator(".body-input").fill(latest_body)
        page.evaluate("window.finishBackup()")
        assert_switch(page, INCOMING["title"], INCOMING["sections"][0]["lines"][0]["body"])
        files = page.evaluate("window.savedFiles")
        switch_backups = [
            data for name, data in files.items()
            if "_outgoing-project_" in name and "_台本切替前_" in name
        ]
        assert len(switch_backups) == 2, files
        assert_snapshot(switch_backups[0])
        assert_snapshot(switch_backups[1], body=latest_body)
        assert not dialogs, dialogs
        assert not downloads
        assert page.evaluate("window.incomingWriteRequests") == 0
        assert "outgoing.json" not in files and "incoming.json" not in files, files


def check_native_open_before_handle_restore(browser):
    with open_editor(browser, permission="granted", picker=True, http=True,
                     pause_handle_restore=True) as (page, dialogs, downloads):
        page.wait_for_function("typeof window.finishHandleRestore === 'function'")
        edit_current(page)
        page.locator("#loadJsonButton").click()
        page.wait_for_function("window.nativePickerCalled")
        page.evaluate("window.finishHandleRestore()")
        assert_switch(page, INCOMING["title"], INCOMING["sections"][0]["lines"][0]["body"])
        assert not dialogs, dialogs
        assert not downloads
        assert page.evaluate("window.incomingWriteRequests") == 0


def check_native_picker_failure_uses_file_input(browser):
    with open_editor(browser, permission="granted", picker="reject", http=True) as (page, dialogs, downloads):
        edit_current(page)
        file_input_load(page)
        assert_switch(page, INCOMING["title"], INCOMING["sections"][0]["lines"][0]["body"])
        assert page.evaluate("window.nativePickerCalled") is True
        assert not dialogs, dialogs
        assert not downloads


def check_file_url_switches_without_confirmation_and_keeps_previous_copy(browser):
    with TemporaryDirectory() as folder, open_editor(
        browser, old_file=None, picker=True, suppress_native_confirm=True,
    ) as (page, dialogs, downloads):
        source_file = Path(folder) / "別の台本.json"
        source_file.write_text(json.dumps(INCOMING, ensure_ascii=False), encoding="utf-8")
        download_button = page.locator("#downloadPreviousJsonButton")
        expect(download_button).to_be_hidden()
        edit_current(page)
        file_input_load(page, source_file)
        assert_switch(page, INCOMING["title"], INCOMING["sections"][0]["lines"][0]["body"])
        expect(page.locator("#loadJsonConfirmDialog")).to_be_hidden()
        assert_snapshot(previous_script(page))
        assert not downloads
        with page.expect_download() as downloaded:
            download_button.click()
        assert_snapshot(json.loads(downloaded.value.path().read_text(encoding="utf-8")))
        assert page.evaluate("window.nativeConfirmCount") == 0
        assert page.evaluate("window.incomingWriteRequests") == 0
        assert page.evaluate("window.nativePickerCalled") is False
        assert not dialogs, dialogs


def mock_existing_save_file(page, *, existing_data=None, name=None):
    page.evaluate("""({existingData, name}) => {
        function installDirectory(existing) {
            const options = {type: existing.type, lastModified: existing.lastModified};
            const handle = {
                name: existing.name,
                kind: 'file',
                queryPermission: async () => 'granted',
                getFile: async () => {
                    const saved = window.savedFiles[existing.name];
                    return saved ? new File([JSON.stringify(saved)], existing.name, options) : existing;
                },
                createWritable: async () => ({
                    write: async blob => { window.savedFiles[existing.name] = JSON.parse(await blob.text()); },
                    close: async () => {},
                }),
            };
            window.saveDirectoryPicks = 0;
            window.showDirectoryPicker = async () => {
                window.saveDirectoryPicks += 1;
                return {
                    getFileHandle: async name => {
                        if (name !== existing.name) throw new Error(`Unexpected file name: ${name}`);
                        return handle;
                    },
                };
            };
        }

        if (name) {
            installDirectory(new File([JSON.stringify(existingData)], name, {type: 'application/json'}));
            return;
        }
        const input = document.querySelector('#loadJsonInput');
        input.addEventListener('change', () => {
            const loaded = input.files[0];
            const options = {type: loaded.type, lastModified: loaded.lastModified};
            installDirectory(existingData === null ? loaded
                : new File([JSON.stringify(existingData)], loaded.name, options));
        }, {capture: true, once: true});
    }""", {"existingData": existing_data, "name": name})


def load_source_without_handle(page, existing_data=None):
    mock_existing_save_file(page, existing_data=existing_data)
    page.locator("#loadJsonInput").set_input_files({
        "name": f"{INCOMING['title']}.json",
        "mimeType": "application/json",
        "buffer": json.dumps(INCOMING, ensure_ascii=False).encode(),
    })
    assert_switch(page, INCOMING["title"], INCOMING["sections"][0]["lines"][0]["body"])
    expect(page.locator("#loadJsonInput")).to_have_value("")
    page.locator(".body-input").fill(EDITED_BODY)


def check_json_save_reconnects_loaded_original(browser):
    with open_editor(browser, old_file=None) as (page, _, downloads):
        load_source_without_handle(page)
        name = f"{INCOMING['title']}.json"
        page.locator("#saveJsonButton").click()
        expect(page.locator("#saveJsonButton")).to_have_attribute("aria-description", f"JSON自動保存先を設定済み: {name}")
        saved = page.evaluate("name => window.savedFiles[name]", name)
        assert saved["projectId"] == INCOMING["projectId"], saved
        assert saved["sections"][0]["lines"][0]["body"] == EDITED_BODY, saved

        latest_body = "再接続後に編集した本文"
        page.locator(".body-input").fill(latest_body)
        page.locator(".body-input").blur()
        page.wait_for_function(
            "([name, body]) => window.savedFiles[name]?.sections[0].lines[0].body === body",
            arg=[name, latest_body],
        )
        assert page.evaluate("window.saveDirectoryPicks") == 1
        assert not downloads


def check_json_save_blocks_different_file_with_same_name(browser):
    with open_editor(browser, old_file=None, expected_alerts=1) as (page, _, downloads):
        load_source_without_handle(page, existing_data={**INCOMING, "projectId": "another-project"})
        page.locator("#saveJsonButton").click()
        expect(page.locator("#saveJsonButton")).to_have_attribute("data-status-warning", "overwrite-blocked")
        expect(page.locator(".body-input")).to_have_text(EDITED_BODY)
        assert page.evaluate("window.savedFiles") == {}
        assert not downloads


def check_json_save_confirms_existing_same_id_without_loaded_source(browser):
    with open_editor(browser, old_file=None, confirm_answers=(False, True)) as (page, dialogs, downloads):
        name = f"{CURRENT['title']}.json"
        mock_existing_save_file(page, existing_data=CURRENT, name=name)
        page.locator(".body-input").fill(EDITED_BODY)
        button = page.locator("#saveJsonButton")
        button.click()
        expect(button).to_have_attribute("aria-description", "JSON保存先の再設定を中止しました")
        assert page.evaluate("window.savedFiles") == {}

        button.click()
        expect(button).to_have_attribute("aria-description", f"JSON自動保存先を設定済み: {name}")
        saved = page.evaluate("name => window.savedFiles[name]", name)
        assert saved["projectId"] == CURRENT["projectId"], saved
        assert saved["sections"][0]["lines"][0]["body"] == EDITED_BODY, saved
        assert [kind for kind, _ in dialogs] == ["prompt", "confirm", "prompt", "confirm"], dialogs
        assert all(name in message and "上書き" in message for kind, message in dialogs if kind == "confirm"), dialogs
        assert not downloads


def check_save_as_blocks_loaded_original(browser):
    with open_editor(browser, old_file=None, expected_alerts=1) as (page, _, downloads):
        load_source_without_handle(page)
        page.locator("#saveJsonAsButton").click()
        expect(page.locator("#saveJsonButton")).to_have_attribute("data-status-warning", "overwrite-blocked")
        expect(page.locator(".body-input")).to_have_text(EDITED_BODY)
        assert page.evaluate("window.savedFiles") == {}
        assert not downloads


def check_file_reader_does_not_wait_for_blob_text(browser):
    with open_editor(browser, old_file=None, stall_file_text=True) as (page, dialogs, downloads):
        edit_current(page)
        file_input_load(page)
        assert_switch(page, INCOMING["title"], INCOMING["sections"][0]["lines"][0]["body"])
        expect(page.locator("#loadJsonConfirmDialog")).to_be_hidden()
        assert_snapshot(previous_script(page))
        assert page.evaluate("window.fileTextCalled") is False
        assert not dialogs, dialogs
        assert not downloads


def check_file_input_can_switch_repeatedly_while_indexeddb_is_pending(browser):
    with open_editor(browser, stall_idb_open=True) as (page, dialogs, downloads):
        edit_current(page)
        file_input_load(page)
        expect(page.locator("#projectTitle")).to_have_value(INCOMING["title"], timeout=2500)
        assert_switch(page, INCOMING["title"], INCOMING["sections"][0]["lines"][0]["body"])
        assert_snapshot(previous_script(page))

        other = script("third-project", "さらに別の台本", "さらに別の本文")
        file_input_load(page, data=other)
        expect(page.locator("#projectTitle")).to_have_value(other["title"], timeout=2500)
        assert_switch(page, other["title"], other["sections"][0]["lines"][0]["body"])
        recovered = previous_script(page)
        assert recovered["projectId"] == INCOMING["projectId"], recovered
        expect(page.locator("#loadJsonConfirmDialog")).to_be_hidden()
        assert not dialogs, dialogs
        assert not downloads


def check_local_load_ignores_stalled_outgoing_permission(browser):
    with open_editor(browser, stall_outgoing_permission=True) as (page, dialogs, downloads):
        page.wait_for_function("window.outgoingPermissionStarted")
        edit_current(page)
        file_input_load(page)
        expect(page.locator("#projectTitle")).to_have_value(INCOMING["title"], timeout=2500)
        assert_switch(page, INCOMING["title"], INCOMING["sections"][0]["lines"][0]["body"])
        expect(page.locator("#loadJsonConfirmDialog")).to_be_hidden()
        assert_snapshot(previous_script(page))
        assert not dialogs, dialogs
        assert not downloads
        assert page.evaluate("window.savedFiles") == {}


def check_invalid_local_json_reports_failure_and_keeps_current_script(browser):
    with open_editor(browser) as (page, dialogs, downloads):
        with page.expect_file_chooser() as chooser:
            page.locator("#loadJsonButton").click()
        chooser.value.set_files({
            "name": "invalid.json", "mimeType": "application/json", "buffer": b"{invalid json",
        })
        expect(page.locator("#loadJsonState")).to_contain_text("読み込めませんでした")
        expect(page.locator("#projectTitle")).to_have_value(CURRENT["title"])
        expect(page.locator("#loadJsonInput")).to_have_value("")
        expect(page.locator("#downloadPreviousJsonButton")).to_be_hidden()
        assert previous_script(page) is None
        assert not dialogs, dialogs
        assert not downloads


def check_switch_after_normal_save(browser):
    with open_editor(browser, permission="granted", http=True) as (page, dialogs, downloads):
        edit_current(page)
        file_input_load(page)
        assert_switch(page, INCOMING["title"], INCOMING["sections"][0]["lines"][0]["body"])
        assert_snapshot(page.evaluate("window.savedFiles['outgoing.json']"))
        assert not dialogs, dialogs
        assert not downloads


def check_opening_same_file_preserves_edits(browser):
    with open_editor(browser, permission="granted", picker="same", http=True) as (page, dialogs, downloads):
        edit_current(page)
        page.locator("#saveJsonButton").evaluate("""button => {
            const attribute = 'aria-description';
            const observer = new MutationObserver(records => {
                const descriptions = [button.getAttribute(attribute), ...records.map(record => record.oldValue)];
                if (descriptions.some(description => description?.includes('現在開いている台本'))) {
                    window.alreadyOpen = true;
                    observer.disconnect();
                }
            });
            observer.observe(button, {attributes: true, attributeFilter: [attribute], attributeOldValue: true});
        }""")
        page.locator("#loadJsonButton").click()
        page.wait_for_function("window.alreadyOpen")
        expect(page.locator("#projectTitle")).to_have_value(EDITED_TITLE)
        expect(page.locator(".body-input")).to_have_text(EDITED_BODY)
        assert not dialogs, dialogs
        assert not downloads


def check_switch_waits_for_save_as(browser):
    with open_editor(browser, permission="granted", pause_save_as=True) as (page, dialogs, downloads):
        edit_current(page)
        page.locator("#saveJsonAsButton").click()
        page.wait_for_function("typeof window.finishPickingSaveDirectory === 'function'")
        file_input_load(page)
        expect(page.locator("#projectTitle")).to_have_value(EDITED_TITLE)
        page.evaluate("window.finishPickingSaveDirectory()")
        assert_switch(page, INCOMING["title"], INCOMING["sections"][0]["lines"][0]["body"])
        saved_copy = page.evaluate("name => window.savedFiles[name]", f"{EDITED_TITLE}.json")
        assert saved_copy["projectId"] not in (CURRENT["projectId"], INCOMING["projectId"]), saved_copy
        assert saved_copy["title"] == EDITED_TITLE, saved_copy
        assert saved_copy["sections"][0]["lines"][0]["body"] == EDITED_BODY, saved_copy
        assert [kind for kind, _ in dialogs] == ["prompt"], dialogs
        assert not downloads


if __name__ == "__main__":
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            for check in [
                check_new_after_denied_save,
                check_fallback_open_and_cancel,
                check_fallback_open_after_legacy_save,
                check_native_open_with_backup,
                check_native_open_before_handle_restore,
                check_native_picker_failure_uses_file_input,
                check_file_url_switches_without_confirmation_and_keeps_previous_copy,
                check_json_save_reconnects_loaded_original,
                check_json_save_blocks_different_file_with_same_name,
                check_json_save_confirms_existing_same_id_without_loaded_source,
                check_save_as_blocks_loaded_original,
                check_file_reader_does_not_wait_for_blob_text,
                check_file_input_can_switch_repeatedly_while_indexeddb_is_pending,
                check_local_load_ignores_stalled_outgoing_permission,
                check_invalid_local_json_reports_failure_and_keeps_current_script,
                check_switch_after_normal_save,
                check_opening_same_file_preserves_edits,
                check_switch_waits_for_save_as,
            ]:
                check(browser)
                print(f"PASS {check.__name__}")
        finally:
            browser.close()
