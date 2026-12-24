/* AKIJ Task Manager — vanilla JS: native drag & drop + keyboard alternative.
   The status dropdown on each card is the keyboard/accessibility path;
   drag & drop is the mouse shortcut. Both call the same PATCH endpoint. */

document.addEventListener("DOMContentLoaded", function () {

  // ---- loading feedback on form submits (UX: never leave UI frozen) ----
  document.querySelectorAll("form").forEach(function (form) {
    form.addEventListener("submit", function () {
      const btn = form.querySelector('button[type="submit"]:not(.card-delete):not(.tag-x)');
      if (btn && !btn.classList.contains("is-loading")) {
        btn.classList.add("is-loading");
        btn.dataset.originalText = btn.textContent;
        btn.textContent = "Saving…";
        btn.disabled = true;
      }
    });
  });

  // ---- focus the flash message for keyboard/screen-reader users ----
  const flash = document.querySelector(".flash");
  if (flash) {
    flash.setAttribute("tabindex", "-1");
    flash.focus({ preventScroll: false });
  }

  // ---- theme switching (light / dark / system) ----
  function applyTheme(choice) {
    const root = document.documentElement;
    if (choice === "system") {
      localStorage.removeItem("tm-theme");
      if (window.matchMedia("(prefers-color-scheme: dark)").matches) root.dataset.theme = "dark";
      else delete root.dataset.theme;
    } else if (choice === "dark") {
      localStorage.setItem("tm-theme", "dark");
      root.dataset.theme = "dark";
    } else {
      localStorage.setItem("tm-theme", "light");
      delete root.dataset.theme;
    }
  }
  const toggleBtn = document.getElementById("themeToggle");
  if (toggleBtn) {
    toggleBtn.addEventListener("click", function () {
      const current = document.documentElement.dataset.theme === "dark" ? "dark" : "light";
      applyTheme(current === "dark" ? "light" : "dark");
    });
  }
  document.querySelectorAll("[data-theme-choice]").forEach(function (btn) {
    btn.addEventListener("click", function () { applyTheme(btn.dataset.themeChoice); });
  });

  // ---- keyboard shortcuts: / search · c quick add · Esc close ----
  document.addEventListener("keydown", function (e) {
    const tag = (e.target.tagName || "").toLowerCase();
    const typing = tag === "input" || tag === "textarea" || tag === "select" || e.target.isContentEditable;
    if (e.key === "Escape") {
      document.querySelectorAll("details[open]").forEach(function (d) { d.removeAttribute("open"); });
      return;
    }
    if (typing || e.ctrlKey || e.metaKey || e.altKey) return;
    if (e.key === "/") {
      const s = document.getElementById("globalSearch");
      if (s) { e.preventDefault(); s.focus(); }
    } else if (e.key === "c" || e.key === "C") {
      const qa = document.getElementById("quickAdd");
      if (qa) {
        e.preventDefault();
        qa.setAttribute("open", "");
        const inp = document.getElementById("quickAddTitle");
        if (inp) inp.focus();
      }
    }
  });

  // ---- bulk selection on /tasks ----
  const selectAll = document.getElementById("selectAll");
  const checkboxes = document.querySelectorAll(".task-check");
  const bulkCount = document.getElementById("bulkCount");
  const bulkAction = document.getElementById("bulkAction");
  const bulkValue = document.getElementById("bulkValue");
  function updateBulkCount() {
    if (!bulkCount) return;
    const n = document.querySelectorAll(".task-check:checked").length;
    bulkCount.textContent = n ? n + " selected" : "";
  }
  if (selectAll) {
    selectAll.addEventListener("change", function () {
      checkboxes.forEach(function (c) { c.checked = selectAll.checked; });
      updateBulkCount();
    });
    checkboxes.forEach(function (c) { c.addEventListener("change", updateBulkCount); });
  }
  if (bulkAction && bulkValue) {
    bulkAction.addEventListener("change", function () {
      const isPriority = bulkAction.value === "priority";
      bulkValue.innerHTML = isPriority
        ? ["Urgent", "High", "Medium", "Low", "None"].map(function (p) { return '<option>' + p + "</option>"; }).join("")
        : ["Completed", "In Progress", "In Review", "Pending", "Blocked"].map(function (s) { return '<option>' + s + "</option>"; }).join("");
    });
  }
  const bulkForm = document.getElementById("bulkForm");
  if (bulkForm) {
    bulkForm.addEventListener("submit", function (e) {
      const n = document.querySelectorAll(".task-check:checked").length;
      if (!n) { e.preventDefault(); alert("Select at least one task first."); return; }
      if (bulkAction.value === "delete" && !confirm("Delete " + n + " task(s) permanently? This cannot be undone.")) {
        e.preventDefault();
      }
    });
  }

  // ---- PWA: service worker registration + install prompt ----
  if ("serviceWorker" in navigator) {
    window.addEventListener("load", function () {
      navigator.serviceWorker.register("/static/sw.js").catch(function () {});
    });
  }
  let installPrompt = null;
  window.addEventListener("beforeinstallprompt", function (e) {
    e.preventDefault();
    installPrompt = e;
    const btn = document.getElementById("installBtn");
    if (btn) btn.hidden = false;
  });
  const installBtn = document.getElementById("installBtn");
  if (installBtn) {
    installBtn.addEventListener("click", async function () {
      if (!installPrompt) return;
      installPrompt.prompt();
      await installPrompt.userChoice;
      installPrompt = null;
      installBtn.hidden = true;
    });
  }
  window.addEventListener("appinstalled", function () {
    const btn = document.getElementById("installBtn");
    if (btn) btn.hidden = true;
  });

  // ---- H1: typed confirmation for permanent delete (client side; server enforces too) ----
  document.querySelectorAll("form[data-typed-confirm]").forEach(function (form) {
    form.addEventListener("submit", function (e) {
      const need = form.dataset.typedConfirm;
      const input = form.querySelector('input[name="confirm"]');
      if (!input || input.value.trim() !== need) {
        e.preventDefault();
        input.focus();
        input.classList.add("confirm-error");
        return;
      }
    });
  });

  // ---- global safety net: any submit that implies permanent delete asks first ----
  document.addEventListener("submit", function (e) {
    const chosen = [...e.target.querySelectorAll("select")].map(function (s) {
      return s.selectedOptions[0] ? s.selectedOptions[0].textContent : "";
    });
    const text = [(e.submitter && e.submitter.textContent) || "",
                  (e.submitter && e.submitter.value) || "", ...chosen].join(" ");
    if (/delete permanently/i.test(text) && !window.confirm("Delete permanently? This cannot be undone.")) {
      e.preventDefault();
    }
  }, true);

  async function setStatus(id, status) {
    const res = await fetch("/api/tasks/" + encodeURIComponent(id), {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ status: status }),
    });
    if (!res.ok) {
      alert("Could not update " + id + ". Reloading the page may help.");
    }
    window.location.reload();
  }

  // ---- keyboard alternative: status dropdown on each card ----
  document.querySelectorAll("select.card-status").forEach(function (sel) {
    sel.addEventListener("change", function () {
      setStatus(sel.dataset.id, sel.value);
    });
  });

  // ---- drag & drop ----
  document.querySelectorAll(".card[draggable='true']").forEach(function (card) {
    card.addEventListener("dragstart", function (e) {
      e.dataTransfer.setData("text/plain", card.dataset.id);
      e.dataTransfer.effectAllowed = "move";
      card.classList.add("dragging");
    });
    card.addEventListener("dragend", function () {
      card.classList.remove("dragging");
    });
  });

  document.querySelectorAll(".column").forEach(function (col) {
    col.addEventListener("dragover", function (e) {
      e.preventDefault();
      e.dataTransfer.dropEffect = "move";
      col.classList.add("drag-over");
    });
    col.addEventListener("dragleave", function () {
      col.classList.remove("drag-over");
    });
    col.addEventListener("drop", function (e) {
      e.preventDefault();
      col.classList.remove("drag-over");
      const id = e.dataTransfer.getData("text/plain");
      const status = col.dataset.status;
      if (id && status) setStatus(id, status);
    });
  });

  // ---- delete with confirmation ----
  document.querySelectorAll(".card-delete").forEach(function (btn) {
    btn.addEventListener("click", async function () {
      const id = btn.dataset.id;
      if (!confirm("Delete task " + id + "? The ID will never be reused.")) return;
      const res = await fetch("/api/tasks/" + encodeURIComponent(id), { method: "DELETE" });
      if (!res.ok) alert("Could not delete " + id + ".");
      window.location.reload();
    });
  });

  // ---- filters that submit on change ----
  document.querySelectorAll("select.auto-submit").forEach(function (sel) {
    sel.addEventListener("change", function () {
      sel.form.submit();
    });
  });
});
