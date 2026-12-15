// Setup and login flows. Session lives in an HttpOnly cookie; the CSRF token
// is kept only in this page's memory and passed via the X-CSRF-Token header.

const showError = (message) => {
    const element = document.getElementById("error");
    if (element) element.textContent = message || "";
};

const postJson = async (url, body, extraHeaders = {}) => {
    const response = await fetch(url, {
        method: "POST",
        headers: { "Content-Type": "application/json", ...extraHeaders },
        credentials: "include",
        body: JSON.stringify(body),
    });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.detail || `HTTP ${response.status}`);
    return data;
};

const setupForm = document.getElementById("setupForm");
if (setupForm) {
    setupForm.addEventListener("submit", async (event) => {
        event.preventDefault();
        showError("");
        try {
            await postJson(
                "/api/setup",
                {
                    username: document.getElementById("username").value.trim(),
                    password: document.getElementById("password").value,
                    display_name: document.getElementById("displayName").value.trim(),
                },
                { "X-Setup-Token": document.getElementById("setupToken").value.trim() }
            );
            window.location.href = "/login";
        } catch (error) {
            showError(error.message);
        }
    });
}

const loginForm = document.getElementById("loginForm");
if (loginForm) {
    loginForm.addEventListener("submit", async (event) => {
        event.preventDefault();
        showError("");
        try {
            await postJson("/api/login", {
                username: document.getElementById("username").value.trim(),
                password: document.getElementById("password").value,
            });
            window.location.href = "/";
        } catch (error) {
            showError(error.message);
        }
    });
}
