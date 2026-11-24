(() => {
  const storageKey = 'rolewatch-preview-setup-v1';
  const defaults = {
    scheduleEnabled: true, schedule: '08:00, 19:00',
    searches: [{ date: 'Today, 8:00 AM', result: '23 sample openings checked', status: 'Partial', source: 'Greenhouse · Acme', error: 'The source did not respond in time.' },
      { date: 'Yesterday, 7:00 PM', result: '21 sample openings checked', status: 'Complete' },
      { date: 'Yesterday, 8:00 AM', result: '18 sample openings checked', status: 'Complete' }],
  };
  const escape = (value) => String(value ?? '').replace(/[&<>"']/g, character => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[character]));
  function read() {
    try { return { ...defaults, ...JSON.parse(localStorage.getItem(storageKey) || '{}') }; }
    catch { return { ...defaults }; }
  }
  function save(state) { localStorage.setItem(storageKey, JSON.stringify(state)); }
  function refresh() { if (typeof window.refreshView === 'function') window.refreshView(); }
  function nextSearch(state) {
    if (!state.scheduleEnabled) return 'Schedule paused';
    const current = new Intl.DateTimeFormat('en-GB', { timeZone: 'America/Sao_Paulo', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }).format(new Date());
    const times = state.schedule.split(',').map(value => value.trim()).filter(value => /^([01]\d|2[0-3]):[0-5]\d$/.test(value)).sort();
    if (!times.length) return 'No search times set';
    const next = times.find(value => value > current);
    return `${next || times[0]} ${next ? 'today' : 'tomorrow'} · São Paulo`;
  }
  function activity(state) {
    const searches = state.searches.map((run, index) => `<div class="setup-run"><div><strong>${escape(run.date)}</strong><p>${escape(run.result)}</p>${run.source ? `<details class="setup-run-issue"><summary>${index === 0 ? 'Source needs attention' : 'View historical source issue'}</summary><p><strong>${escape(run.source)}</strong> · ${escape(run.error)}</p>${index === 0 ? '<button class="secondary" id="retry-search" type="button">Retry source</button>' : '<p>Resolved in a later sample check</p>'}</details>` : ''}</div><span class="setup-run-status ${run.status === 'Partial' ? 'partial' : ''}">${escape(run.status)}</span></div>`).join('');
    return `<div class="setup-layout"><div class="setup-main"><section class="card setup-card"><div class="setup-card-heading"><div><h2>Search activity</h2><p class="muted">See when Rolewatch checked for roles and whether sources need attention.</p></div><button class="secondary" id="activity-search" type="button">Run search</button></div>
      <div class="setup-runs">${searches}</div></section>
      <section class="card setup-card"><div class="setup-card-heading"><div><h2>Schedule</h2><p class="muted">Choose when the demo checks for new roles.</p></div></div><form id="schedule-form"><label class="setup-toggle"><input type="checkbox" name="enabled" ${state.scheduleEnabled ? 'checked' : ''}><span>Scheduled searches</span></label><label class="field setup-field"><span class="setup-label">Search times</span><span class="setup-hint">Use 24-hour times separated by commas</span><input name="schedule" value="${escape(state.schedule)}" placeholder="08:00, 19:00" required></label><p class="setup-help">America/São Paulo · The computer and worker need to be running.</p><div class="setup-save"><button class="primary" type="submit">Save schedule</button><span class="setup-feedback" role="status"></span></div></form></section></div>
      <aside class="setup-side"><div class="setup-note"><span class="kicker">NEXT SCHEDULED SEARCH</span><h3 id="next-search-summary">${escape(nextSearch(state))}</h3><p>Schedule changes are saved in this preview and do not start real searches.</p></div></aside></div>`;
  }
  window.renderSetup = () => activity(read());
  window.demoActivitySummary = () => {
    const recent = read().searches[0];
    return { status: recent.status === 'Partial' ? '1 source unavailable' : 'Up to date', detail: `Last checked ${recent.date.toLowerCase()}`, busy: false, needsAttention: recent.status === 'Partial' };
  };
  window.runDemoSearch = (retry = false) => {
    const state = read();
    state.searches = [{ date: 'Just now', result: retry === true ? 'Greenhouse · Acme sample retry succeeded' : 'Sample source checks completed', status: 'Complete' }, ...state.searches].slice(0, 6);
    save(state);
    refresh();
  };
  window.bindSetup = (tab) => {
    if (tab === 'activity') {
      document.getElementById('activity-search')?.addEventListener('click', () => window.runDemoSearch());
      document.getElementById('retry-search')?.addEventListener('click', () => window.runDemoSearch(true));
      document.getElementById('schedule-form')?.addEventListener('submit', event => {
        event.preventDefault();
        const form = event.currentTarget; const values = new FormData(form); const input = form.elements.schedule;
        const times = input.value.split(',').map(value => value.trim());
        const valid = times.every(value => /^([01]\d|2[0-3]):[0-5]\d$/.test(value));
        input.setCustomValidity(valid ? '' : 'Enter times as HH:MM, separated by commas.');
        if (!form.reportValidity()) return;
        const state = read(); state.scheduleEnabled = values.has('enabled'); state.schedule = times.join(', '); save(state);
        document.getElementById('next-search-summary').textContent = nextSearch(state);
        form.querySelector('.setup-feedback').textContent = 'Saved in this preview';
      });
      document.querySelector('#schedule-form input[name="schedule"]')?.addEventListener('input', event => event.currentTarget.setCustomValidity(''));
    }
  };
})();
