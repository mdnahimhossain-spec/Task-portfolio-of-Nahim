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
