(() => {
  const reasons = {
    skip: [
      { code: "location", label: "Location or work arrangement doesn't work", group: "Preferences" },
      { code: "compensation", label: "Compensation doesn't meet my needs", group: "Preferences" },
      { code: "local-employer", label: "I prefer an employer based outside my country", group: "Preferences" },
      { code: "work-mismatch", label: "The work doesn't match what I want", group: "Preferences" },
      { code: "skill-gap", label: "The role requires experience I don't have", group: "Preferences" },
      { code: "prefer-not", label: "I'd rather not apply", group: "Preferences" },
      { code: "eligibility-error", label: "The location or eligibility was wrong", group: "Possible errors" },
      { code: "pay-error", label: "The compensation information was wrong", group: "Possible errors" }
    ],
    restore: [
      { code: "eligible", label: "I can work from my location", group: "Possible errors" },
      { code: "pay-acceptable", label: "The compensation works for me", group: "Possible errors" },
      { code: "work-relevant", label: "The work is relevant to me", group: "Possible errors" },
      { code: "skills-sufficient", label: "My experience is a good fit", group: "Possible errors" },
      { code: "want-to-consider", label: "I'd like to consider this role", group: "Preferences" },
      { code: "changed-mind", label: "I changed my mind", group: "Preferences" }
    ]
  };
  const options = [...reasons.skip, ...reasons.restore];
  const escape = (value) => String(value ?? "").replace(/[&<>"']/g, (char) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
  })[char]);

  function label(code, originCountry) {
    if (code === "local-employer" && originCountry) {
      return `Prefer an employer based outside ${originCountry}`;
    }
    return options.find((option) => option.code === code)?.label || "Reason unavailable";
  }

  function prompt(action, job, previous, onSave) {
    if (!reasons[action] || !job || typeof onSave !== "function") return;

    const old = document.getElementById("feedback-dialog");
    if (old) old.remove();

    const dialog = document.createElement("dialog");
    dialog.id = "feedback-dialog";
    dialog.dataset.jobId = job.id;
    dialog.className = "feedback-dialog";
    dialog.setAttribute("aria-labelledby", "feedback-title");
    const isRestore = action === "restore";
    const sourceQueue = job.feedback?.sourceQueue || job.sourceQueue || job.queue;
    const fromScreened = isRestore && sourceQueue === "screened";
    const direction = job.pendingDecision ? (isRestore ? "Restore role" : "Skip role") : (isRestore ? "Moved to your inbox" : "Skipped");
    const context = fromScreened ? (job.reason || "Previously screened out") : isRestore ? "Previously skipped" : "You chose to skip this role";
    const evidence = isRestore && job.reason?.toLowerCase().includes("compensation")
      ? job.payEvidence
      : isRestore && job.reason?.toLowerCase().includes("pay")
        ? job.payEvidence
        : job.placeEvidence;
    dialog.innerHTML = `
      <form method="dialog" class="feedback-form">
        <header><div><span class="feedback-eyebrow">${escape(direction)}</span><h2 id="feedback-title">${job.pendingDecision ? (isRestore ? "Restore this role?" : "Skip this role?") : "Edit reason"}</h2></div><button type="button" class="feedback-close" aria-label="Close">×</button></header>
        <p class="feedback-intro">${escape(job.title)} at ${escape(job.company)}</p>
        ${job.pendingDecision && !isRestore ? "" : `<div class="feedback-context"><strong>${escape(context)}</strong>${fromScreened && evidence ? `<p>“${escape(evidence)}”</p>` : ""}</div>`}
        <label class="feedback-select-label" for="feedback-reason">Reason <span>Optional</span></label>
        <select id="feedback-reason" name="feedback-reason">
          <option value="">No reason</option>
          ${reasons[action].map((option) => `<option value="${escape(option.code)}" ${previous === option.code ? "selected" : ""}>${escape(label(option.code, job.originCountry || job.feedback?.originCountry))}</option>`).join("")}
        </select>
        <p class="feedback-help">Your choice stays with this role in this preview.</p>
        <div class="feedback-actions"><button type="button" class="feedback-remove">${previous && !job.pendingDecision ? "Remove reason" : "Cancel"}</button><button type="submit" class="feedback-save">${job.pendingDecision ? (isRestore ? "Restore to inbox" : "Skip role") : "Save"}</button></div>
      </form>`;
    document.body.append(dialog);

    dialog.querySelector(".feedback-close").addEventListener("click", () => dialog.close());
    dialog.querySelector(".feedback-remove").addEventListener("click", () => {
      if (previous && !job.pendingDecision) onSave(null);
      dialog.close();
    });
    dialog.querySelector("form").addEventListener("submit", (event) => {
      event.preventDefault();
      const selected = dialog.querySelector("#feedback-reason");
      onSave(selected.value || null);
      dialog.close();
    });
    dialog.addEventListener("close", () => dialog.remove(), { once: true });
    dialog.showModal();
    dialog.querySelector("#feedback-reason").focus();
  }

  function renderSummary(jobs) {
    const signals = (Array.isArray(jobs) ? jobs : []).filter((job) => {
      const feedback = job.feedback;
      return feedback && reasons[feedback.action]?.some((option) => option.code === feedback.reason);
    });
    if (!signals.length) {
      return '<div class="feedback-summary"><p>No reasons added yet. Reasons you add when skipping or restoring a role will appear here.</p></div>';
    }
    const groups = [
      { title: "Skipped roles", select: (f) => f.action === "skip" },
      { title: "Restored screened roles", select: (f) => f.action === "restore" && f.sourceQueue === "screened" },
      { title: "Restored previously skipped roles", select: (f) => f.action === "restore" && f.sourceQueue !== "screened" }
    ];
    const sections = groups.map((group) => {
      const entries = signals.filter((job) => group.select(job.feedback));
      if (!entries.length) return "";
      return `<section class="feedback-summary-group"><h4>${group.title} · ${entries.length}</h4><ul>${entries.map((job) => {
        const feedback = job.feedback;
        const option = reasons[feedback.action].find((item) => item.code === feedback.reason);
        const isError = group.title === "Restored screened roles" && option.group === "Possible errors" || feedback.action === "skip" && option.group === "Possible errors";
        const snapshot = feedback.evidence || {};
        const evidence = [snapshot.screeningReason, snapshot.locationQuote, snapshot.payQuote, snapshot.employerCountry ? `Employer country: ${snapshot.employerCountry}` : ""].filter(Boolean).join(" · ");
        return `<li class="feedback-case"><div><strong>${escape(job.title)} · ${escape(job.company)}</strong><span>${escape(label(feedback.reason, feedback.originCountry))} <small>· ${isError ? "Possible error" : "Preference"}</small></span>${evidence ? `<small>Decision evidence: ${escape(evidence)}</small>` : ""}</div></li>`;
      }).join("")}</ul></section>`;
    }).join("");
    return `<div class="feedback-summary"><p>Showing ${signals.length} recorded ${signals.length === 1 ? "reason" : "reasons"}. These are saved in the preview; matching is unchanged.</p>${sections}</div>`;
  }

  window.screenFeedback = { prompt, renderSummary, label };
})();
