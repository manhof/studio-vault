/**
 * Track Lyrics editor, 1-click Copy, Reveal lyrics.txt, and offline extraction panel.
 */

import { api, el } from "./api.js";
import { Bus } from "./bus.js";
import { toast } from "./toasts.js";

function formatProvenance(lyrics) {
  if (!lyrics || (!lyrics.text && !lyrics.is_instrumental)) {
    return "No lyrics saved yet. Click Extract Offline or type/paste lyrics below.";
  }
  const parts = [];
  if (lyrics.is_instrumental) parts.push("Instrumental");
  if (lyrics.edited_manually) parts.push("Manual");
  else if (lyrics.model) parts.push(lyrics.model.split("/").pop());
  if (lyrics.vocal_isolation) parts.push("Demucs");
  if (lyrics.source_bounce) parts.push(lyrics.source_bounce);
  return parts.join(" · ");
}

export function createLyricsSection(detail) {
  const projectId = detail.project_id;
  let currentLyrics = { ...(detail.lyrics || {}) };
  let sidecarPath = detail.lyrics_file_tilde || null;

  const textArea = el("textarea", {
    className: "text-input lyrics-textarea",
    rows: 8,
    placeholder: "Paste or extract lyrics here — automatically synced to lyrics.txt and project.json...",
  }, currentLyrics.text || "");

  const instChk = el("input", { type: "checkbox", checked: Boolean(currentLyrics.is_instrumental) });
  const metaLine = el("div", { className: "muted-meta mono" }, formatProvenance(currentLyrics));

  const syncUi = () => {
    textArea.disabled = instChk.checked;
    metaLine.textContent = formatProvenance(currentLyrics);
    revealBtn.hidden = !sidecarPath;
    copyBtn.disabled = !textArea.value.trim();
  };

  const copyBtn = el("button", {
    type: "button",
    className: "ghost-btn small-btn",
    onClick: async () => {
      const txt = textArea.value.trim();
      if (!txt) return;
      try {
        await navigator.clipboard.writeText(txt);
        toast("Lyrics copied to clipboard", { kind: "ok" });
      } catch {
        textArea.select();
        document.execCommand("copy");
        toast("Lyrics copied to clipboard", { kind: "ok" });
      }
    },
  }, "Copy Lyrics");

  const saveBtn = el("button", {
    type: "button",
    className: "ghost-btn small-btn",
    onClick: async () => {
      saveBtn.disabled = true;
      try {
        const res = await api("update_project_lyrics", {
          project_id: projectId,
          text: textArea.value,
          is_instrumental: instChk.checked,
        });
        currentLyrics = res.lyrics || {};
        sidecarPath = res.lyrics_file_tilde || null;
        textArea.value = currentLyrics.text || "";
        syncUi();
        toast(sidecarPath ? "Saved lyrics to lyrics.txt & project.json" : "Lyrics status saved to project.json", { kind: "ok" });
        Bus.emit("project:refresh", { projectId });
      } catch (err) {
        toast(`Lyrics save failed: ${err.message}`, { kind: "error" });
      } finally {
        saveBtn.disabled = false;
      }
    },
  }, "Save Lyrics");

  const extractBtn = el("button", {
    type: "button",
    className: "ghost-btn small-btn",
    onClick: async () => {
      const hasManual = Boolean(currentLyrics.edited_manually && (currentLyrics.text || "").trim());
      extractBtn.disabled = true;
      const origLabel = extractBtn.textContent;
      extractBtn.textContent = "Extracting...";
      try {
        const res = await api("extract_project_lyrics", {
          project_id: projectId,
          force: hasManual,
        });
        currentLyrics = res.lyrics || {};
        sidecarPath = res.lyrics_file_tilde || null;
        textArea.value = currentLyrics.text || "";
        instChk.checked = Boolean(currentLyrics.is_instrumental);
        syncUi();
        if (currentLyrics.is_instrumental) {
          toast("Detected instrumental track (no vocals found)", { kind: "ok" });
        } else {
          toast("Offline lyrics extracted & saved to lyrics.txt", { kind: "ok" });
        }
        Bus.emit("project:refresh", { projectId });
      } catch (err) {
        toast(`Lyrics extraction failed: ${err.message}`, { kind: "error" });
      } finally {
        extractBtn.disabled = false;
        extractBtn.textContent = origLabel;
      }
    },
  }, "Extract Offline");

  const revealBtn = el("button", {
    type: "button",
    className: "ghost-btn small-btn",
    onClick: async () => {
      if (!sidecarPath) return;
      try {
        await api("reveal_in_finder", { path: sidecarPath });
      } catch (err) {
        toast(err.message, { kind: "error" });
      }
    },
  }, "Reveal lyrics.txt");

  instChk.addEventListener("change", syncUi);
  textArea.addEventListener("input", () => { copyBtn.disabled = !textArea.value.trim(); });
  syncUi();

  return el("section", { className: "panel-section" }, [
    el("div", { className: "section-header" }, [
      el("h3", { className: "field-caption" }, "Lyrics (lyrics.txt)"),
      el("div", { className: "row-actions" }, [copyBtn, extractBtn, revealBtn, saveBtn]),
    ]),
    metaLine,
    el("label", { className: "checkbox-inline" }, [instChk, "Instrumental track (no vocals)"]),
    textArea,
  ]);
}
