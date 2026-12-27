(() => {
    "use strict";
    const config = document.currentScript.dataset;
    const sessionKey = "finflow_django_admin_session";
    function publish(key, value) {
        try {
            if (localStorage.getItem(key) !== value) localStorage.setItem(key, value);
        } catch {
            // Le contrôle auprès du serveur au retour sur l’onglet reste disponible.
        }
    }
    let session = config.session;
    let deadline = Date.now() + Number(config.remaining);
    let csrf = document.querySelector('input[name="csrfmiddlewaretoken"]')?.value;
    let locked = false;
    let needsReauthentication = false;
    let position;
    let lastSent = 0;
    let timer, trailing, activityRequest, checking;

    const dialog = document.createElement("dialog");
    dialog.id = "admin-session-dialog";
    dialog.setAttribute("aria-labelledby", "admin-session-heading");
    dialog.innerHTML = '<h2 id="admin-session-heading">Session verrouillée</h2><p>Votre formulaire reste ouvert dans cet onglet.</p><p role="status"></p><a target="_blank" rel="noopener">Se reconnecter</a><button type="button">Reprendre</button>';
    const message = dialog.querySelector('[role="status"]');
    dialog.querySelector("a").href = config.login;
    dialog.querySelector("button").addEventListener("click", () => verify());
    dialog.addEventListener("cancel", event => event.preventDefault());
    document.body.append(dialog);

    function setDeadline(until) {
        deadline = until;
        clearTimeout(timer);
        timer = setTimeout(checkTime, Math.max(0, deadline - Date.now()));
    }
    function checkTime() {
        if (Date.now() >= deadline && !locked) {
            lock();
            void verify();
        }
    }
    function lock() {
        if (!locked) position = { x: window.scrollX, y: window.scrollY, focus: document.activeElement };
        clearTimeout(timer);
        clearTimeout(trailing);
        locked = true;
        document.documentElement.classList.add("admin-session-locked");
        if (!dialog.open) dialog.showModal();
    }
    function postActivity() {
        return fetch(config.state, {
            method: "POST", credentials: "same-origin", cache: "no-store",
            headers: { "X-CSRFToken": csrf || "" },
            body: new URLSearchParams({ session, action: "activity" }),
        });
    }
    async function verify() {
        if (checking) return checking;
        checking = (async () => {
            try {
                const res = await fetch(config.state, { cache: "no-store", credentials: "same-origin" });
                if (!res.ok) {
                    lock();
                    if (res.status === 401) needsReauthentication = true;
                    message.textContent = "Reconnectez-vous avec votre compte pour reprendre.";
                    return;
                }
                const data = await res.json();
                if (data.authority !== config.authority) {
                    lock();
                    location.replace(config.home);
                    return;
                }
                if (needsReauthentication && data.session === session) return;
                // Un délai serveur plus récent peut venir d'une interaction dans un autre onglet.
                session = data.session;
                csrf = data.csrf;
                document.querySelectorAll('input[name="csrfmiddlewaretoken"]').forEach(input => { input.value = csrf; });
                setDeadline(Date.now() + data.idle_remaining_ms);
                publish(sessionKey, session);
                locked = false;
                needsReauthentication = false;
                dialog.close();
                document.documentElement.classList.remove("admin-session-locked");
                if (position) {
                    position.focus?.focus({ preventScroll: true });
                    window.scrollTo(position.x, position.y);
                    position = undefined;
                }
                message.textContent = "";
            } catch {
                lock();
                message.textContent = "La session ne peut pas être vérifiée. Réessayez lorsque la connexion sera rétablie.";
            }
        })().finally(() => { checking = null; });
        return checking;
    }
    function sendActivity() {
        if (activityRequest) return activityRequest;
        if (locked || Date.now() >= deadline) {
            checkTime();
            return Promise.resolve(false);
        }
        lastSent = Date.now();
        const previous = session;
        activityRequest = postActivity().then(async res => {
            if (!res.ok || session !== previous || locked) {
                if (!res.ok) lock();
                return false;
            }
            const data = await res.json();
            setDeadline(Date.now() + data.idle_remaining_ms);
            publish(sessionKey + "_deadline", JSON.stringify([session, deadline]));
            return true;
        }).catch(() => false).finally(() => { activityRequest = null; });
        return activityRequest;
    }
    function interact(event) {
        if (!event.isTrusted || locked || document.hidden) return;
        checkTime();
        if (locked) return;
        clearTimeout(trailing);
        const wait = Math.max(0, lastSent + 12000 - Date.now());
        if (wait) trailing = setTimeout(sendActivity, wait);
        else void sendActivity();
    }
    for (const type of ["pointerdown", "keydown", "input", "wheel"]) {
        document.addEventListener(type, interact, { passive: true, capture: true });
    }
    // Le navigateur quitte la page lors d’une soumission native. Confirmer d’abord que
    // le serveur autorise toujours cette session pour conserver la saisie en cas d'expiration.
    const verifiedForms = new WeakSet();
    const pendingForms = new WeakSet();
    document.addEventListener("submit", async event => {
        const form = event.target;
        if (form.method.toLowerCase() !== "post" || verifiedForms.delete(form)) return;
        event.preventDefault();
        event.stopImmediatePropagation();
        if (pendingForms.has(form)) return;
        pendingForms.add(form);
        clearTimeout(trailing);
        const active = await sendActivity();
        pendingForms.delete(form);
        if (active) {
            verifiedForms.add(form);
            form.requestSubmit(event.submitter || undefined);
        } else {
            lock();
            message.textContent = "Vérifiez votre session avant d’enregistrer le formulaire.";
        }
    }, true);
    window.addEventListener("storage", event => {
        if (event.key === sessionKey && event.newValue !== session) {
            lock();
            void verify();
        }
        if (event.key === sessionKey + "_deadline" && event.newValue) {
            try {
                const [other, until] = JSON.parse(event.newValue);
                if (other === session && !locked && until > deadline) void verify();
            } catch { /* Les échéances sont toujours validées par le serveur. */ }
        }
    });
    window.addEventListener("focus", () => { checkTime(); void verify(); });
    document.addEventListener("visibilitychange", () => {
        if (!document.hidden) { checkTime(); void verify(); }
    });
    window.addEventListener("pageshow", event => {
        if (event.persisted) { lock(); void verify(); }
    });
    setDeadline(deadline);
    void verify();
})();
