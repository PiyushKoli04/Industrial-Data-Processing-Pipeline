(() => {
  "use strict";

  const api = window.DocuSheet;
  const showToast =
    api?.showToast ||
    ((message) => {
      window.alert(message);
    });

  const deleteForm = document.querySelector("[data-delete-account-form]");
  if (deleteForm) {
    deleteForm.addEventListener("submit", (event) => {
      const passwordInput = deleteForm.querySelector('input[name="password"]');
      if (!passwordInput || !passwordInput.value) {
        event.preventDefault();
        passwordInput?.focus();
        showToast("Enter your password to delete your account.", "error");
        return;
      }
      const confirmed = window.confirm(
        "Delete your account permanently? All documents, stored files, exports, templates and verified records listed here will be removed. This cannot be undone."
      );
      if (!confirmed) {
        event.preventDefault();
        return;
      }
      const submit = deleteForm.querySelector('button[type="submit"]');
      if (submit) {
        submit.disabled = true;
        submit.textContent = "Deleting your account…";
      }
      deleteForm.setAttribute("aria-busy", "true");
    });
  }

  const avatarInput = document.getElementById("profile-avatar-file");
  if (avatarInput) {
    const maxKb = Number(avatarInput.getAttribute("data-max-kb") || 0);
    avatarInput.addEventListener("change", () => {
      const file = avatarInput.files?.[0];
      if (!file) return;
      if (file.size === 0) {
        showToast("The selected image is empty.", "error");
        avatarInput.value = "";
        return;
      }
      if (maxKb && file.size > maxKb * 1024) {
        showToast("That image is too large. Choose a smaller file.", "error");
        avatarInput.value = "";
      }
    });
  }

  // Prevent accidental double submissions of long-running profile forms.
  document.querySelectorAll(".profile-form").forEach((form) => {
    if (form.hasAttribute("data-delete-account-form")) return;
    form.addEventListener("submit", () => {
      const submit = form.querySelector('button[type="submit"]');
      if (submit) {
        submit.disabled = true;
        submit.setAttribute("aria-busy", "true");
      }
    });
  });
})();
