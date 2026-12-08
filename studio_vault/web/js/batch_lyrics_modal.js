/**
 * Library-wide offline batch lyrics extraction modal with dry-run preview and live progress.
 */

import { api, el } from "./api.js";
import { Bus } from "./bus.js";
import { modal, toast } from "./toasts.js";

export async function openBatchLyricsModal() {
  try {
    let preview = await api("plan_batch_lyrics", { force: false });
    const tools = preview.tools || {};
    if (!tools.mlx_whisper_available) {
      toast("mlx_whisper CLI not found. Install MIT-licensed mlx-whisper to run offline extraction.", { kind: "error" });
      return;
    }

    const summaryEl = el("p", { className: "modal-copy" });
    const listHost = el("div", { className: "form-stack", style: { maxHeight: "220px", overflowY: "auto" } });
    const forceChk = el("input", { type: "checkbox", checked: false });
    const demucsChk = el("input", {
      type: "checkbox",
      checked: Boolean(tools.default_vocal_isolation),
      disabled: !tools.demucs_available,
    });

    const renderPreview = (data) => {
      summaryEl.textContent = `${data.extract_count} track(s) queued for offline extraction · ${data.skipped_count} skipped (up to date, manually edited, or no audio bounce). Model: ${tools.default_model || "whisper-large-v3-turbo"}.`;
      listHost.innerHTML = "";
      if (!data.candidates?.length) {
        listHost.appendChild(el("p", { className: "empty-hint" }, "All tracks with audio bounces already have lyrics (or check Force to re-extract)."));
        return;
      }
      for (const c of data.candidates.slice(0, 30)) {
        listHost.appendChild(el("div", { className: "card-subtle form-stack" }, [
          el("strong", {}, c.title || c.project_id),
          el("div", { className: "muted-meta mono" }, c.bounce_name || c.file_path),
        ]));
      }
      if (data.candidates.length > 30) {
        listHost.appendChild(el("div", { className: "muted-meta" }, `…and ${data.candidates.length - 30} more track(s)`));
      }
    };

    forceChk.addEventListener("change", async () => {
      try {
        preview = await api("plan_batch_lyrics", { force: forceChk.checked });
        renderPreview(preview);
      } catch (err) {
        toast(err.message, { kind: "error" });
      }
    });
    renderPreview(preview);

    const demucsLabel = tools.demucs_available
      ? "Isolate vocals with Demucs (MIT, higher accuracy on club/electronic mixes)"
      : "Isolate vocals with Demucs (not installed — using direct mlx-whisper)";

    const ok = await modal({
      title: "Batch Extract Lyrics Offline (MIT)",
      body: el("div", { className: "form-stack" }, [
        summaryEl,
        el("label", { className: "checkbox-inline" }, [demucsChk, demucsLabel]),
        el("label", { className: "checkbox-inline" }, [forceChk, "Force re-extract (overwrite existing & manual lyrics)"]),
        listHost,
      ]),
      buttons: [
        { label: "Cancel", value: false },
        { label: "Start Offline Extraction", value: true, primary: true },
      ],
    });
    if (!ok) return;

    const job = await api("start_batch_lyrics_job", {
      force: forceChk.checked,
      use_vocal_isolation: demucsChk.checked,
    });
    await showProgressModal(job.job_id);
  } catch (err) {
    toast(`Batch lyrics failed: ${err.message}`, { kind: "error" });
  }
}

async function showProgressModal(jobId) {
  const statusEl = el("p", { className: "modal-copy" }, "Starting offline lyrics extraction...");
  const barFill = el("div", { className: "progress-bar-fill", style: { width: "0%" } });
  const bar = el("div", { className: "progress-bar" }, [barFill]);
  const eventsHost = el("div", { className: "form-stack", style: { maxHeight: "200px", overflowY: "auto" } });
  let pollTimer = null;
  let modalOpen = true;

  const updateView = (snap) => {
    if (!modalOpen) return;
    const pct = snap.total ? Math.round((snap.completed / snap.total) * 100) : 100;
    barFill.style.width = `${pct}%`;
    statusEl.textContent = `${snap.completed}/${snap.total} · ${snap.extracted_count} vocal, ${snap.instrumental_count} instrumental, ${snap.error_count} errors — ${snap.current_step || ""}`;
    eventsHost.innerHTML = "";
    for (const ev of [...(snap.recent_events || [])].reverse()) {
      const badge = !ev.ok ? "❌ Error" : (ev.is_instrumental ? "🎹 Instrumental" : "🎤 Lyrics");
      eventsHost.appendChild(el("div", { className: "muted-meta mono" }, `${badge} · ${ev.title}${ev.error ? ` (${ev.error})` : ""}`));
    }
  };

  const finishJob = (snap) => {
    if (pollTimer) {
      clearInterval(pollTimer);
      pollTimer = null;
    }
    if (snap?.state === "completed") {
      toast(`Lyrics extracted for ${snap.extracted_count} track(s) (${snap.instrumental_count} instrumental)`, { kind: "ok" });
      Bus.emit("projects:reload");
    } else if (snap?.state === "cancelled") {
      toast(`Batch lyrics cancelled after ${snap.completed}/${snap.total} track(s)`, { kind: "info" });
      Bus.emit("projects:reload");
    } else if (snap?.state === "failed") {
      toast(`Batch lyrics failed: ${snap.error || "Unknown error"}`, { kind: "error" });
    }
  };

  const tick = async () => {
    try {
      const snap = await api("get_batch_lyrics_job", { job_id: jobId });
      updateView(snap);
      if (snap.state !== "running") finishJob(snap);
    } catch (err) {
      finishJob({ state: "failed", error: err.message });
    }
  };
  pollTimer = setInterval(tick, 1200);
  tick();

  const action = await modal({
    title: "Extracting Lyrics Offline...",
    body: el("div", { className: "form-stack" }, [statusEl, bar, eventsHost]),
    buttons: [
      { label: "Stop After Current Track", value: "cancel" },
      { label: "Run in Background", value: "close", primary: true },
    ],
  });
  modalOpen = false;

  if (action === "cancel") {
    await api("cancel_batch_lyrics_job", { job_id: jobId }).catch(() => {});
    toast("Batch lyrics cancellation requested", { kind: "info" });
  }
}
