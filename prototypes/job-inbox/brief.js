(() => {
  const key = 'rolewatch-preview-brief-v1';
  const countryCodes = ["AD", "AE", "AF", "AG", "AI", "AL", "AM", "AO", "AQ", "AR", "AS", "AT", "AU", "AW", "AX", "AZ", "BA", "BB", "BD", "BE", "BF", "BG", "BH", "BI", "BJ", "BL", "BM", "BN", "BO", "BQ", "BR", "BS", "BT", "BV", "BW", "BY", "BZ", "CA", "CC", "CD", "CF", "CG", "CH", "CI", "CK", "CL", "CM", "CN", "CO", "CR", "CU", "CV", "CW", "CX", "CY", "CZ", "DE", "DJ", "DK", "DM", "DO", "DZ", "EC", "EE", "EG", "EH", "ER", "ES", "ET", "FI", "FJ", "FK", "FM", "FO", "FR", "GA", "GB", "GD", "GE", "GF", "GG", "GH", "GI", "GL", "GM", "GN", "GP", "GQ", "GR", "GS", "GT", "GU", "GW", "GY", "HK", "HM", "HN", "HR", "HT", "HU", "ID", "IE", "IL", "IM", "IN", "IO", "IQ", "IR", "IS", "IT", "JE", "JM", "JO", "JP", "KE", "KG", "KH", "KI", "KM", "KN", "KP", "KR", "KW", "KY", "KZ", "LA", "LB", "LC", "LI", "LK", "LR", "LS", "LT", "LU", "LV", "LY", "MA", "MC", "MD", "ME", "MF", "MG", "MH", "MK", "ML", "MM", "MN", "MO", "MP", "MQ", "MR", "MS", "MT", "MU", "MV", "MW", "MX", "MY", "MZ", "NA", "NC", "NE", "NF", "NG", "NI", "NL", "NO", "NP", "NR", "NU", "NZ", "OM", "PA", "PE", "PF", "PG", "PH", "PK", "PL", "PM", "PN", "PR", "PS", "PT", "PW", "PY", "QA", "RE", "RO", "RS", "RU", "RW", "SA", "SB", "SC", "SD", "SE", "SG", "SH", "SI", "SJ", "SK", "SL", "SM", "SN", "SO", "SR", "SS", "ST", "SV", "SX", "SY", "SZ", "TC", "TD", "TF", "TG", "TH", "TJ", "TK", "TL", "TM", "TN", "TO", "TR", "TT", "TV", "TW", "TZ", "UA", "UG", "UM", "US", "UY", "UZ", "VA", "VC", "VE", "VG", "VI", "VN", "VU", "WF", "WS", "YE", "YT", "ZA", "ZM", "ZW"];
  const names = new Intl.DisplayNames(['en'], { type: 'region' });
  const countryName = code => names.of(code) || code;
  const countries = countryCodes.map(code => ({ code, name: countryName(code) })).sort((a, b) => a.name.localeCompare(b.name));
  const regions = {
    LATAM: 'AR BO BR BZ CL CO CR CU DO EC GT HN HT MX NI PA PE PR PY SV UY VE',
    AMERICAS: 'AG AI AR AW BB BL BM BO BQ BR BS BZ CA CL CO CR CU CW DM DO EC FK GD GF GL GP GT GY HN HT JM KN KY LC MF MQ MS MX NI PA PE PM PR PY SR SV SX TC TT US UY VC VE VG VI',
    EUROPE: 'AD AL AT AX BA BE BG BY CH CY CZ DE DK EE ES FI FO FR GB GG GI GR HR HU IE IM IS IT JE LI LT LU LV MC MD ME MK MT NL NO PL PT RO RS RU SE SI SJ SK SM UA VA',
    EMEA: 'AD AE AL AM AT AX AZ BA BE BF BG BH BJ BY CD CF CG CH CI CM CV CY CZ DE DJ DK DZ EE EG EH ER ES ET FI FO FR GA GB GE GG GH GI GM GN GQ GR GW HR HU IE IL IM IQ IR IS IT JE JO KE KM KW LB LI LR LS LT LU LV LY MA MC MD ME MG MK ML MR MT MU MW MZ NA NE NG NL NO OM PL PS PT QA RE RO RS RU RW SA SC SD SE SH SI SJ SK SL SM SN SO SS ST SY SZ TD TG TN TR TZ UA UG VA YE YT ZA ZM ZW',
    APAC: 'AF AS AU BD BN BT CC CK CN CX FJ FM GU HK ID IN IO JP KH KI KP KR LA LK MH MM MN MO MP MV MY NC NF NP NR NU NZ PF PG PH PK PN PW SB SG TH TK TL TO TV TW UM VN VU WF WS',
  };
  Object.keys(regions).forEach(key => { regions[key] = new Set(regions[key].split(' ')); });
  const esc = value => String(value ?? '').replace(/[&<>"']/g, ch => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch]));
  const split = value => String(value || '').split('\n').map(part => part.trim()).filter(Boolean);
  function read() {
    try {
      const saved = JSON.parse(localStorage.getItem(key) || 'null');
      if (saved) return { employerPreference: 'any', ...saved };
      const previous = JSON.parse(localStorage.getItem('rolewatch-preview-setup-v1') || '{}');
      return { residence: 'BR', authorized: [], employerPreference: 'any', minimumAnnual: Number(previous.reference || 144000) * 0.75, targetAnnual: Number(previous.preferred || 185000), payPeriod: 'annual',
        titles: previous.titles != null ? split(previous.titles) : ['AI Architect', 'Applied AI Engineer', 'Data Platform Lead'],
        desired: previous.desired != null ? split(previous.desired) : ['AI-enabled products and agentic workflows', 'Data platform architecture'],
        avoid: previous.avoided != null ? split(previous.avoided) : ['Sales-heavy roles', 'Reporting-only work'] };
    } catch { return { residence: 'BR', authorized: [], employerPreference: 'any', minimumAnnual: 108000, targetAnnual: 185000, payPeriod: 'annual', titles: [], desired: [], avoid: [] }; }
  }
  function evaluate(job) {
    const state = read(); const coverage = job.coverage || {}; const reasons = [];
    const excluded = coverage.excludedCountries || [];
    const listed = coverage.countries || []; const regionCodes = (coverage.regions || []).map(region => region.toUpperCase());
    let location = 'unknown';
    if (excluded.includes(state.residence)) { location = 'excluded'; reasons.push(`${countryName(state.residence)} is explicitly excluded.`); }
    else if (!coverage.unknown && (coverage.worldwide || listed.includes(state.residence) || regionCodes.some(region => regions[region]?.has(state.residence)))) {
      location = 'eligible'; reasons.push(`Remote work from ${countryName(state.residence)} is included.`);
    } else if (!coverage.unknown && (listed.length || regionCodes.length) && regionCodes.every(region => regions[region])) {
      location = 'excluded'; reasons.push(`The stated work locations do not include ${countryName(state.residence)}.`);
    } else reasons.push('The posting does not establish where remote work is allowed.');
    let authorization = 'not_required';
    if (Array.isArray(job.authorizationCountries) && job.authorizationCountries.length) {
      if (job.authorizationCountries.some(code => state.authorized.includes(code))) { authorization = 'eligible'; reasons.push('A stated authorization requirement matches your saved countries.'); }
      else { authorization = 'unknown'; reasons.push('Confirm the required work authorization.'); }
    }
    const pay = typeof job.payMaxAnnual === 'number' && Number.isFinite(job.payMaxAnnual) ? (job.payMaxAnnual < state.minimumAnnual ? 'excluded' : 'eligible') : 'unknown';
    if (pay === 'excluded') reasons.push('The published maximum is below your minimum.');
    if (pay === 'unknown') reasons.push('Comparable pay is not stated.');
    return { location, authorization, pay, reasons };
  }
  const options = (selected, empty) => `<option value="">${empty}</option>` + countries.map(country => `<option value="${country.code}" ${selected === country.code ? 'selected' : ''}>${esc(country.name)}</option>`).join('');
  const chips = (values, kind, label) => values.map((value, index) => `<span class="brief-chip">${esc(kind === 'authorized' ? countryName(value) : value)}<button type="button" data-remove="${kind}" data-index="${index}" aria-label="Remove ${esc(kind === 'authorized' ? countryName(value) : value)} from ${label}">×</button></span>`).join('');
  function tagField(state, field, title, help, placeholder) {
    return `<section class="brief-tag-field"><h3>${title}</h3><p>${help}</p><div class="brief-chips" id="brief-${field}-chips">${chips(state[field], field, title)}</div><div class="brief-add"><label class="brief-sr" for="brief-${field}">Add ${title.toLowerCase()}</label><input id="brief-${field}" placeholder="${placeholder}"><button type="button" class="secondary" data-add="${field}">Add</button></div></section>`;
  }
  function render() {
    const state = read(); const divisor = state.payPeriod === 'monthly' ? 12 : 1;
    const skills = window.profileSkills?.read() || [];
    return `<div class="brief-layout"><div class="brief-main"><form id="brief-form">
      <section class="card brief-card"><div class="brief-heading"><div><h2>Where you can work</h2><p>Country where you’ll actually work, plus any separate work authorizations.</p></div></div><div class="brief-countries"><label class="brief-field"><span>Country of residence</span><small>Where you plan to perform the work remotely.</small><select id="brief-residence" required>${options(state.residence, 'Choose a country')}</select></label><label class="brief-field"><span>Additional work authorization</span><small>Add countries where you have permission to work.</small><select id="brief-authorized"><option value="">Add an authorized country</option>${countries.filter(c => !state.authorized.includes(c.code)).map(c => `<option value="${c.code}">${esc(c.name)}</option>`).join('')}</select></label></div><div class="brief-chips" id="brief-authorized-chips">${chips(state.authorized, 'authorized', 'work authorization')}</div><p class="brief-note">Authorization alone does not establish that a role allows remote work from your country. Unclear locations stay visible for review.</p><label class="brief-field brief-employer"><span>Employer headquarters</span><small>Optional preference based on the employer’s headquarters, separate from where you work or have authorization.</small><select id="brief-employer"><option value="any" ${state.employerPreference === 'any' ? 'selected' : ''}>Any country</option><option value="abroad" ${state.employerPreference === 'abroad' ? 'selected' : ''}>Prefer employers abroad</option><option value="exclude-local" ${state.employerPreference === 'exclude-local' ? 'selected' : ''}>Exclude employers based in my country</option></select></label><p class="brief-note">Unknown headquarters stay visible. The preference to work for employers abroad affects order.</p></section>
      <section class="card brief-card"><h2>Compensation</h2><p>Set a minimum and an aspirational target in USD.</p><div class="brief-pay"><label class="brief-field"><span>Pay period</span><select id="brief-period"><option value="annual" ${state.payPeriod === 'annual' ? 'selected' : ''}>Per year</option><option value="monthly" ${state.payPeriod === 'monthly' ? 'selected' : ''}>Per month</option></select></label><label class="brief-field"><span>Minimum · USD</span><input id="brief-minimum" type="number" min="1" max="10000000" step="any" required value="${state.minimumAnnual / divisor}"></label><label class="brief-field"><span>Target · USD</span><input id="brief-target" type="number" min="1" max="10000000" step="any" required value="${state.targetAnnual / divisor}"></label></div><p class="brief-note">A comparable published maximum below your minimum is screened out. Undisclosed or incomparable pay stays visible.</p></section>
      <section class="card brief-card"><h2>Work you’re looking for</h2><p>Titles guide discovery. Work descriptions guide assessment of what the role actually involves.</p><div class="brief-tag-grid">${tagField(state, 'titles', 'Role titles', 'Titles to search for', 'Add a title')}${tagField(state, 'desired', 'Desired work', 'Responsibilities you want', 'Add desired work')}${tagField(state, 'avoid', 'Work to avoid', 'Exclude when it is the main focus', 'Add work to avoid')}</div></section>
      <div class="brief-actions"><button class="primary" type="submit">Save search brief</button><span id="brief-feedback" role="status"></span></div></form></div><aside class="brief-side"><div class="brief-summary"><span class="kicker">SEARCH SUMMARY</span><h3 id="brief-summary-location">Remote from ${esc(countryName(state.residence))}</h3><p id="brief-summary-pay">Minimum $${Math.round(state.minimumAnnual).toLocaleString('en-US')} / year</p><p>Fit considers your role titles, desired work, exclusions and ${skills.length} saved ${skills.length === 1 ? 'skill' : 'skills'}.</p><p>Edits update the sample eligibility and pay assessments in this preview.</p></div></aside></div>`;
  }
  function bind() {
    const state = read(); const form = document.getElementById('brief-form');
    if (!form) return;
    const repaint = field => {
      const labels = { titles:'Role titles', desired:'Desired work', avoid:'Work to avoid', authorized:'work authorization' };
      document.getElementById(`brief-${field}-chips`).innerHTML = chips(state[field], field, labels[field]);
      if (field === 'authorized') document.getElementById('brief-authorized').innerHTML = `<option value="">Add an authorized country</option>${countries.filter(c => !state.authorized.includes(c.code)).map(c => `<option value="${c.code}">${esc(c.name)}</option>`).join('')}`;
    };
    form.addEventListener('click', event => {
      const remove = event.target.closest('[data-remove]');
      if (remove) { state[remove.dataset.remove].splice(Number(remove.dataset.index), 1); repaint(remove.dataset.remove); return; }
      const add = event.target.closest('[data-add]');
      if (add) { const field = add.dataset.add; const input = document.getElementById(`brief-${field}`); const value = input.value.trim();
        if (value && !state[field].some(item => item.toLowerCase() === value.toLowerCase())) state[field].push(value);
        input.value = ''; repaint(field); input.focus(); }
    });
    for (const field of ['titles', 'desired', 'avoid']) document.getElementById(`brief-${field}`).addEventListener('keydown', event => {
      if (event.key === 'Enter') { event.preventDefault(); form.querySelector(`[data-add="${field}"]`).click(); }
    });
    document.getElementById('brief-authorized').addEventListener('change', event => {
      if (event.target.value && !state.authorized.includes(event.target.value)) state.authorized.push(event.target.value);
      repaint('authorized');
    });
    document.getElementById('brief-period').addEventListener('change', event => {
      const factor = event.target.value === 'monthly' ? 1 / 12 : 12;
      for (const id of ['brief-minimum','brief-target']) { const input = document.getElementById(id); input.value = Math.round(Number(input.value) * factor * 100) / 100; }
    });
    form.addEventListener('submit', event => {
      event.preventDefault(); const period = document.getElementById('brief-period').value; const factor = period === 'monthly' ? 12 : 1;
      const minimum = Number(document.getElementById('brief-minimum').value) * factor; const target = Number(document.getElementById('brief-target').value) * factor;
      const targetInput = document.getElementById('brief-target'); targetInput.setCustomValidity(target < minimum ? 'Target must be at least the minimum.' : '');
      if (!form.reportValidity()) return;
      state.residence = document.getElementById('brief-residence').value; state.employerPreference = document.getElementById('brief-employer').value; state.minimumAnnual = minimum; state.targetAnnual = target; state.payPeriod = period;
      localStorage.setItem(key, JSON.stringify(state)); document.getElementById('brief-feedback').textContent = 'Saved in this preview';
      document.getElementById('brief-summary-location').textContent = `Remote from ${countryName(state.residence)}`;
      document.getElementById('brief-summary-pay').textContent = `Minimum $${Math.round(minimum).toLocaleString('en-US')} / year`;
      if (typeof window.briefChanged === 'function') window.briefChanged();
    });
    for (const id of ['brief-target','brief-minimum']) document.getElementById(id).addEventListener('input', () => document.getElementById('brief-target').setCustomValidity(''));
  }
  window.roleBrief = { render, bind, read, countryName, evaluate };
})();
