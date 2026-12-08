/**
 * Library-wide project.json maintenance modals: normalized artist/collaborator
 * credit sync and invalid / auto-pulled catalog release-date audit & cleanup.
 */

import { api, el } from "./api.js";
import { openBatchLyricsModal } from "./batch_lyrics_modal.js";
import { openBatchReleaseLookupModal } from "./batch_lookup_modal.js";
import { Bus } from "./bus.js";
import { openCombineDuplicatesModal } from "./duplicate_merge_ui.js";
import { modal, toast } from "./toasts.js";

function extractCleanupItems(res) {
  return res?.items || res?.affected || res?.tracks || res?.changes || res?.sample_changes || [];
}

function extractCleanupCount(res, items) {
  return res?.cleared_count ?? res?.affected_count ?? res?.updated_count ?? items.length;
}

async function openNormalizeCreditsModal() {
  try {
    const preview = await api("repair_library_credits", { dry_run: true });
    if (!preview.updated_count) {
      toast("All project.json files already match normalized artist & collaborator credits.", { kind: "ok" });
      return;
    }
    const sampleRows = (preview.sample_changes || []).slice(0, 12).map((ch) =>
      el("div", { className: "card-subtle form-stack" }, [
        el("strong", {}, ch.title_before !== ch.title_after ? `${ch.title_before || "Untitled"} → ${ch.title_after}` : (ch.title_after || ch.project_id)),
        el("div", { className: "muted-meta mono" }, [
          `Artist: ${ch.artist_before || "—"} → ${ch.artist_after || "—"}`,
          ch.collaborators_after?.length ? ` · w/ ${ch.collaborators_after.join(", ")}` : "",
          ch.remixer_after ? ` · Remixer: ${ch.remixer_after}` : "",
        ].join("")),
      ])
    );
    const ok = await modal({
      title: "Normalize project.json Credits",
      body: el("div", { className: "form-stack" }, [
        el("p", { className: "modal-copy" }, `${preview.updated_count} of ${preview.total_projects} project.json file(s) have missing/BPM/compound credits ready to normalize for ${preview.primary_artist || "Primary Artist"}.`),
        el("div", { className: "form-stack", style: { maxHeight: "260px", overflowY: "auto" } }, sampleRows),
      ]),
      buttons: [{ label: "Cancel", value: false }, { label: "Write to project.json", value: true, primary: true }],
    });
    if (!ok) return;
    const res = await api("repair_library_credits", { dry_run: false });
    toast(`Normalized credits written to ${res.updated_count} project.json file(s)`, { kind: "ok" });
    Bus.emit("projects:reload");
  } catch (err) {
    toast(err.message, { kind: "error" });
  }
}

async function openCleanReleaseDatesModal() {
  try {
    let preview = await api("clean_release_dates", { dry_run: true, clear_bootleg_dates: true });
    const summaryEl = el("p", { className: "modal-copy" });
    const listHost = el("div", { className: "form-stack", style: { maxHeight: "260px", overflowY: "auto" } });
    const chk = el("input", { type: "checkbox", checked: true });

    const renderPreview = (data) => {
      const items = extractCleanupItems(data);
      const count = extractCleanupCount(data, items);
      summaryEl.textContent = count
        ? `${count} track(s) have unsigned or bootleg/edit auto-pulled release dates ready to clear.`
        : "No unsigned or auto-pulled bootleg/edit release dates found.";
      listHost.innerHTML = "";
      if (!items.length) {
        listHost.appendChild(el("p", { className: "empty-hint" }, "All project.json release dates comply with signed-track rules."));
        return;
      }
      for (const it of items) {
        const relDate = it.release_date_before || it.release_date || it.previous_release_date || "—";
        listHost.appendChild(el("div", { className: "card-subtle form-stack" }, [
          el("div", { className: "pill-row" }, [
            el("strong", {}, it.title || it.project_id || "Untitled"),
            el("span", { className: "chip mono" }, it.project_type || it.type || "original"),
            el("span", { className: "chip" }, it.status || "wip"),
          ]),
          el("div", { className: "muted-meta mono" }, `Label: ${it.label || "—"} · ${relDate} -> Clear`),
        ]));
      }
    };

    chk.addEventListener("change", async () => {
      try {
        preview = await api("clean_release_dates", { dry_run: true, clear_bootleg_dates: chk.checked });
        renderPreview(preview);
      } catch (err) { toast(err.message, { kind: "error" }); }
    });
    renderPreview(preview);

    const ok = await modal({
      title: "Clean Invalid / Auto-Pulled Release Dates",
      body: el("div", { className: "form-stack" }, [
        summaryEl,
        el("label", { className: "checkbox-inline" }, [chk, "Also clear catalog-pulled release dates on Bootlegs & Edits"]),
        listHost,
      ]),
      buttons: [
        { label: "Cancel", value: false },
        { label: "Clear Release Dates in project.json", value: true, primary: true },
      ],
    });
    if (!ok) return;
    const res = await api("clean_release_dates", { dry_run: false, clear_bootleg_dates: chk.checked });
    const cleared = extractCleanupCount(res, extractCleanupItems(res));
    toast(`Cleared release dates in ${cleared} project.json file(s)`, { kind: "ok" });
    Bus.emit("projects:reload");
  } catch (err) {
    toast(err.message, { kind: "error" });
  }
}

export function renderMaintenanceActions() {
  return el("div", { className: "row-actions", style: { marginLeft: "0" } }, [
    el("button", {
      type: "button",
      className: "ghost-btn small-btn",
      onClick: openNormalizeCreditsModal,
    }, "Clean Up Artist & Collaborator Names"),
    el("button", {
      type: "button",
      className: "ghost-btn small-btn",
      onClick: openCleanReleaseDatesModal,
    }, "Clean Up Extra Release Dates"),
    el("button", {
      type: "button",
      className: "ghost-btn small-btn",
      onClick: openBatchReleaseLookupModal,
    }, "Find Release Info & Links"),
    el("button", {
      type: "button",
      className: "ghost-btn small-btn",
      onClick: openBatchLyricsModal,
    }, "Extract Lyrics Offline..."),
    el("button", {
      type: "button",
      className: "ghost-btn small-btn",
      onClick: () => openCombineDuplicatesModal(),
    }, "Combine Duplicate Song Folders..."),
  ]);
}
