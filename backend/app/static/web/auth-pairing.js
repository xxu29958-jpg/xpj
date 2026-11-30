(function () {
    "use strict";
    var CODE_ONLY_RE = /^(?:(?:设备)?(?:连接码|绑定码)\s*[:：]?\s*)?([0-9\s-]*)$/;
    var URL_TOKEN_RE = /[a-z][a-z0-9+.-]*:\/\/[\x21-\x7e]+/gi;
    var HANDOFF_CODE_RE = /(?:^|[^0-9])([0-9]{8}|[0-9]{4}[ \t-][0-9]{4})(?:$|[^0-9])/g;
    var HANDOFF_LABEL_RE = /^(?:[\s，；:：-]|地址|服务地址|设备|连接码|绑定码)*$/;
    var ORIGIN_MISMATCH_MESSAGE = "粘贴的连接信息属于其他地址，未填入连接码。请确认当前打开的是目标小票夹网址。";

    function parseOriginUrl(token) {
        try {
            var url = new URL(token);
            if ((url.protocol === "https:" || url.protocol === "http:") && !url.username && !url.password) return url;
        } catch (_) {}
        return null;
    }

    function extractHandoffUrlCode(url, raw, token) {
        if (raw === token && url.pathname === "/web/auth/login" && !url.search) {
            var frag = /^#pairing=([0-9]{8})$/.exec(url.hash);
            return frag ? frag[1] : null;
        }
        if (url.pathname !== "/" || url.search || url.hash) return null;
        var rest = raw.replace(token, " ");
        var codes = Array.from(rest.matchAll(HANDOFF_CODE_RE), function (m) { return m[1]; });
        if (codes.length !== 1) return null;
        return HANDOFF_LABEL_RE.test(rest.replace(codes[0], " ")) ? codes[0].replace(/\D/g, "") : null;
    }

    function parsePairingInput(raw, currentOrigin) {
        var text = String(raw || "").trim();
        if (text.length > 2048) return {kind: "invalid"};
        var bare = CODE_ONLY_RE.exec(text);
        if (bare) {
            var digits = bare[1].replace(/\D/g, "");
            return digits.length <= 8 ? {kind: "code", code: digits} : {kind: "invalid"};
        }
        var urls = text.match(URL_TOKEN_RE) || [];
        var url = urls.length === 1 ? parseOriginUrl(urls[0]) : null;
        if (!url) return {kind: "invalid"};
        if (url.origin !== currentOrigin) return {kind: "mismatch"};
        var code = extractHandoffUrlCode(url, text, urls[0]);
        return code ? {kind: "code", code: code} : {kind: "invalid"};
    }

    function readPairing() {
        var code = new URLSearchParams(window.location.hash.slice(1)).get("pairing");
        if (code === null) return;
        window.history.replaceState(null, "", window.location.pathname + window.location.search);
        var input = document.querySelector("[name=pairing_code]");
        var hint = document.querySelector("[data-pairing-scan-hint]");
        if (input && /^[0-9]{8}$/.test(code)) {
            input.value = code;
            if (hint) hint.textContent = "连接码已从二维码填好。确认这是你自己的设备后，点击连接。";
        } else if (hint) {
            hint.textContent = "二维码中的连接码不完整，请重新扫码或手动输入。";
        }
    }
    window.addEventListener("hashchange", readPairing);
    readPairing();

    var codeInput = document.querySelector("[name=pairing_code]");
    var form = document.querySelector("form[action='/web/auth/login']");
    var errorBox = document.querySelector("[data-pairing-error]");
    if (codeInput) {
        codeInput.addEventListener("input", function () {
            var parsed = parsePairingInput(codeInput.value, window.location.origin);
            if (parsed.kind === "code") {
                if (parsed.code !== codeInput.value) codeInput.value = parsed.code;
                if (errorBox && errorBox.dataset.localOriginError === "1") {
                    errorBox.hidden = true;
                    delete errorBox.dataset.localOriginError;
                }
            } else if (parsed.kind === "mismatch" && errorBox) {
                errorBox.textContent = ORIGIN_MISMATCH_MESSAGE;
                errorBox.dataset.localOriginError = "1";
                errorBox.hidden = false;
            }
        });
    }

    if (!form || !errorBox) return;
    var submitting = false;
    form.addEventListener("submit", async function (event) {
        event.preventDefault();
        if (submitting) return;
        var checked = codeInput ? parsePairingInput(codeInput.value, window.location.origin) : {kind: "invalid"};
        if (checked.kind !== "code" || checked.code.length !== 8) {
            errorBox.textContent = checked.kind === "mismatch"
                ? ORIGIN_MISMATCH_MESSAGE
                : "请输入当前小票夹生成的 8 位连接码。";
            errorBox.dataset.localOriginError = "1";
            errorBox.hidden = false;
            errorBox.scrollIntoView({block: "nearest"});
            return;
        }
        if (codeInput.value !== checked.code) codeInput.value = checked.code;
        delete errorBox.dataset.localOriginError;
        submitting = true;
        var body = new FormData(form);
        var controls = Array.from(form.elements).map(function (control) {
            return [control, control.disabled];
        });
        controls.forEach(function (item) { item[0].disabled = true; });
        errorBox.hidden = true;
        var navigating = false;
        try {
            // Keep the existing POST, cookie attempt and server redirect contract.
            // Failed input stays only in this document; credentials are not persisted.
            var response = await fetch(form.action, {method: "POST", body: body, credentials: "same-origin"});
            var target = new URL(response.url);
            if (response.ok && target.origin === location.origin && target.pathname !== "/web/auth/login") {
                navigating = true;
                location.assign(target.href);
                return;
            }
            var rejected = new DOMParser().parseFromString(await response.text(), "text/html");
            var message = rejected.querySelector("[data-pairing-error]");
            errorBox.textContent = message && message.textContent.trim() || "连接未完成。输入已保留，请重试。";
        } catch (_) {
            errorBox.textContent = "暂时无法确认连接结果。输入已保留，请恢复连接后重试。";
        } finally {
            if (!navigating) {
                controls.forEach(function (item) { item[0].disabled = item[1]; });
                submitting = false;
                errorBox.hidden = false;
                errorBox.scrollIntoView({block: "nearest"});
            }
        }
    });
})();
