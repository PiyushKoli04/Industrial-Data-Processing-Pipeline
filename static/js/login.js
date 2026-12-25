const configNode = document.getElementById("firebase-web-config");
const button = document.getElementById("google-signin");
const statusNode = document.getElementById("login-status");
const csrfMeta = document.querySelector('meta[name="csrf-token"]');
const REDIRECT_FLAG = "docusheetFirebaseRedirect";

let firebaseAuth = null;
let googleProvider = null;
let authApi = null;
let busy = false;

function setStatus(message, isError = false) {
  if (!statusNode) return;
  statusNode.textContent = message || "";
  statusNode.classList.toggle("is-error", Boolean(isError));
}

function setBusy(value) {
  busy = value;
  if (!button) return;
  button.disabled = value;
  button.setAttribute("aria-busy", value ? "true" : "false");
}

function readWebConfig() {
  if (!configNode) return null;
  try {
    const parsed = JSON.parse(configNode.textContent || "{}");
    return parsed && typeof parsed === "object" ? parsed : null;
  } catch (error) {
    return null;
  }
}

function rememberRedirect() {
  try {
    window.sessionStorage.setItem(REDIRECT_FLAG, "1");
  } catch (error) {
    // Storage can be blocked in privacy modes; the popup flow still works.
  }
}

function consumeRedirectFlag() {
  try {
    if (window.sessionStorage.getItem(REDIRECT_FLAG) !== "1") return false;
    window.sessionStorage.removeItem(REDIRECT_FLAG);
    return true;
  } catch (error) {
    return false;
  }
}

async function submitIdToken(user) {
  const idToken = await user.getIdToken(true);
  if (!button) throw new Error("Sign-in is unavailable.");
  const csrfToken = csrfMeta ? csrfMeta.getAttribute("content") : "";
  const response = await fetch(button.dataset.loginUrl || "/auth/firebase", {
    method: "POST",
    credentials: "same-origin",
    headers: {
      "Content-Type": "application/json",
      Accept: "application/json",
      "X-CSRF-Token": csrfToken
    },
    body: JSON.stringify({
      idToken,
      next: button.dataset.next || "/"
    })
  });
  let data = {};
  try {
    data = await response.json();
  } catch (error) {
    data = {};
  }
  if (!response.ok) {
    if (response.status === 403) {
      throw new Error("Your sign-in session expired. Reload the page and try again.");
    }
    throw new Error(data.error || "Google sign-in could not be completed.");
  }
  setStatus("Signing you in\u2026");
  window.location.assign(data.redirect || "/");
}

async function completeSignIn(user) {
  if (!user) return;
  setStatus("Verifying your Google account\u2026");
  await submitIdToken(user);
}

async function loadFirebase() {
  if (authApi) return authApi;
  const config = readWebConfig();
  if (
    !config ||
    !config.apiKey ||
    !config.authDomain ||
    !config.projectId ||
    !config.appId
  ) {
    throw new Error("Google sign-in is not configured for this site.");
  }
  const [appModule, authModule] = await Promise.all([
    import("https://www.gstatic.com/firebasejs/11.6.0/firebase-app.js"),
    import("https://www.gstatic.com/firebasejs/11.6.0/firebase-auth.js")
  ]);
  const app = appModule.initializeApp(config);
  firebaseAuth = authModule.getAuth(app);
  await authModule.setPersistence(
    firebaseAuth,
    authModule.browserSessionPersistence
  );
  googleProvider = new authModule.GoogleAuthProvider();
  googleProvider.setCustomParameters({ prompt: "select_account" });
  authApi = authModule;
  return authApi;
}

function describeError(error) {
  const code = error && typeof error === "object" ? error.code : "";
  switch (code) {
    case "auth/popup-closed-by-user":
    case "auth/cancelled-popup-request":
      return "Sign-in was cancelled.";
    case "auth/network-request-failed":
      return "Network error. Check your connection and try again.";
    case "auth/unauthorized-domain":
      return "This domain is not authorized in Firebase Authentication.";
    case "auth/operation-not-allowed":
      return "Google sign-in is not enabled for this Firebase project.";
    default:
      break;
  }
  if (error instanceof TypeError) {
    return "Could not load Google sign-in. Check your connection and try again.";
  }
  if (error instanceof Error && error.message) return error.message;
  return "Google sign-in could not be completed.";
}

async function startSignIn() {
  if (busy || !button) return;
  setBusy(true);
  setStatus("Opening Google sign-in\u2026");
  try {
    const api = await loadFirebase();
    const result = await api.signInWithPopup(firebaseAuth, googleProvider);
    await completeSignIn(result.user);
  } catch (error) {
    const code = error && typeof error === "object" ? error.code : "";
    if (
      code === "auth/popup-blocked" ||
      code === "auth/operation-not-supported-in-this-environment"
    ) {
      try {
        rememberRedirect();
        await authApi.signInWithRedirect(firebaseAuth, googleProvider);
        return;
      } catch (redirectError) {
        consumeRedirectFlag();
        setBusy(false);
        setStatus(describeError(redirectError), true);
        return;
      }
    }
    if (
      code === "auth/popup-closed-by-user" ||
      code === "auth/cancelled-popup-request"
    ) {
      setBusy(false);
      setStatus("Sign-in was cancelled.");
      return;
    }
    setBusy(false);
    setStatus(describeError(error), true);
  }
}

async function finishRedirectSignIn() {
  setBusy(true);
  setStatus("Completing Google sign-in\u2026");
  try {
    const api = await loadFirebase();
    const result = await api.getRedirectResult(firebaseAuth);
    if (result && result.user) {
      await completeSignIn(result.user);
      return;
    }
    setBusy(false);
    setStatus("");
  } catch (error) {
    setBusy(false);
    setStatus(describeError(error), true);
  }
}

if (button) {
  button.addEventListener("click", startSignIn);
  if (consumeRedirectFlag()) {
    finishRedirectSignIn();
  }
}
