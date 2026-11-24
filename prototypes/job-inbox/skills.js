(() => {
  const key = 'rolewatch-preview-skills-v1';
  const knownSkills = [
    'Python', 'SQL', 'JavaScript', 'TypeScript', 'Java', 'Go', 'Rust', 'R', 'Bash',
    'React', 'Next.js', 'Node.js', 'FastAPI', 'Django', 'Flask',
    'AWS', 'Azure', 'Google Cloud', 'Docker', 'Kubernetes', 'Terraform',
    'Snowflake', 'PostgreSQL', 'BigQuery', 'dbt', 'Spark', 'Airflow', 'Databricks',
    'Data engineering', 'Data architecture', 'Data modeling', 'Data governance',
    'Data analytics', 'Analytics engineering', 'Business intelligence', 'ETL', 'ELT',
    'Machine learning', 'Deep learning', 'Natural language processing', 'Computer vision',
    'Generative AI', 'Large language models', 'LLM', 'RAG', 'Retrieval augmented generation',
    'Agentic workflows', 'AI agents', 'Agent orchestration', 'MCP', 'Context engineering',
    'Knowledge graphs', 'Vector databases', 'Prompt engineering', 'Evaluation',
    'Product management', 'Project management', 'Leadership', 'Stakeholder management',
    'Communication', 'Data visualization', 'Tableau', 'Power BI', 'PostHog', 'Git'
  ];
  const escape = value => String(value ?? '').replace(/[&<>"']/g, char => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[char]));
  function load() {
    try {
      const state = JSON.parse(localStorage.getItem(key) || '{}');
      return { skills: Array.isArray(state.skills) ? state.skills : [], resume: state.resume || '' };
    } catch { return { skills: [], resume: '' }; }
  }
  function save(state) { localStorage.setItem(key, JSON.stringify(state)); }
  function extractSkills(text) {
    const normalized = text.replace(/[\u2010-\u2015]/g, '-').replace(/\s+/g, ' ');
    return knownSkills.filter(skill => {
      const pattern = skill.replace(/[.*+?^${}()|[\]\\]/g, '\\$&').replace(/ /g, '[\\s-]+');
      return new RegExp('(?:^|[^a-z0-9])' + pattern + '(?=$|[^a-z0-9])', 'i').test(normalized);
    });
  }
  async function extractText(file) {
    const extension = file.name.split('.').pop().toLowerCase();
    if (extension === 'txt') return file.text();
    if (extension === 'pdf') {
      const pdfjs = await import('./vendor/pdf.min.mjs');
      pdfjs.GlobalWorkerOptions.workerSrc = new URL('./vendor/pdf.worker.min.mjs', document.baseURI).href;
      const pdf = await pdfjs.getDocument({ data: await file.arrayBuffer() }).promise;
      let text = '';
      for (let pageNumber = 1; pageNumber <= pdf.numPages; pageNumber++) {
        const page = await pdf.getPage(pageNumber);
        const content = await page.getTextContent();
        text += content.items.map(item => (item.str || '') + (item.hasEOL ? '\n' : '')).join('') + '\n';
      }
      await pdf.destroy();
      return text;
    }
    if (extension === 'docx') {
      if (!window.mammoth) {
        await new Promise((resolve, reject) => {
          const script = document.createElement('script');
          script.src = './vendor/mammoth.browser.min.js';
          script.onload = resolve;
          script.onerror = () => reject(new Error('Could not load the document reader.'));
          document.head.appendChild(script);
        });
      }
      return (await window.mammoth.extractRawText({ arrayBuffer: await file.arrayBuffer() })).value;
    }
    throw new Error('Choose a PDF, DOCX, or TXT file.');
  }
  let candidates = [];
  let pendingFile = '';
  function candidateMarkup() {
    if (!pendingFile) return '';
    if (!candidates.length) return '<p class="skills-empty">No recognized skills found. You can add them manually below.</p>';
    return '<p class="skills-review-label">Select the skills you want to add</p><div class="skills-candidates">' +
      candidates.map((skill, i) => '<label><input type="checkbox" checked value="' + i + '"><span>' + escape(skill) + '</span></label>').join('') +
      '</div><div class="skills-review-actions"><button class="primary" type="button" id="skills-add-selected">Add selected skills</button><button class="secondary" type="button" id="skills-cancel">Cancel</button></div>';
  }
  function skillsMarkup(state) {
    if (!state.skills.length) return '<p class="skills-empty">No skills added yet. Upload a résumé or add one manually.</p>';
    return '<ul class="skills-list">' + state.skills.map((skill, index) => '<li><span><strong>' + escape(skill.name) + '</strong><small>' + escape(skill.source) + '</small></span><button type="button" data-skill-remove="' + index + '" aria-label="Remove ' + escape(skill.name) + '">×</button></li>').join('') + '</ul>';
  }
  function render() {
    const state = load();
    return '<div class="skills-layout"><div class="skills-main"><section class="card skills-card"><div class="skills-heading"><div><h2>Résumé and skills</h2><p>Give Rolewatch evidence of what you have done. Your search preferences describe the work you want next.</p></div></div>' +
      '<div class="skills-upload"><div class="skills-upload-icon" aria-hidden="true">↑</div><div><strong>Import from your résumé</strong><p>Choose a PDF, DOCX, or TXT file. Review recognized skills before adding them.</p><label class="secondary skills-file">Choose file<input id="skills-file" type="file" accept=".pdf,.docx,.txt,application/pdf,application/vnd.openxmlformats-officedocument.wordprocessingml.document,text/plain"></label><small id="skills-file-status" role="status">' + (state.resume ? 'Last reviewed · ' + escape(state.resume) : 'Processed locally in this preview') + '</small></div></div>' +
      '<div id="skills-review" aria-live="polite">' + candidateMarkup() + '</div></section>' +
      '<section class="card skills-card"><div class="skills-heading"><div><h2>Your skills</h2><p>Review, remove, or add skills. Each item shows where it came from.</p></div><span class="skills-count">' + state.skills.length + '</span></div>' +
      '<form id="skills-form" class="skills-form"><label class="sr-only" for="skills-input">Add a skill</label><input id="skills-input" name="skill" type="text" maxlength="100" placeholder="Add a skill, e.g. Python" required><button type="submit" class="secondary">Add skill</button></form><div id="skills-list">' + skillsMarkup(state) + '</div><p id="skills-message" class="skills-message" role="status"></p></section></div>' +
      '<aside class="skills-aside"><h3>How this helps</h3><p>Skills provide supporting evidence alongside your search preferences. A missing skill is not automatically a reason to exclude a role.</p><p>Recognized terms are suggestions. Check the list and add anything the reader missed.</p><p>Changes stay in this browser’s preview.</p></aside></div>';
  }
  function bind() {
    const fileInput = document.getElementById('skills-file');
    fileInput?.addEventListener('change', async () => {
      const file = fileInput.files?.[0];
      if (!file) return;
      const status = document.getElementById('skills-file-status');
      const review = document.getElementById('skills-review');
      candidates = []; pendingFile = ''; review.innerHTML = '';
      status.textContent = 'Reading ' + file.name + '…';
      try {
        const text = await extractText(file);
        if (!text.trim()) throw new Error('No readable text found. Try a text-based file or add skills manually.');
        candidates = extractSkills(text);
        pendingFile = file.name;
        status.textContent = candidates.length + ' recognized skill' + (candidates.length === 1 ? '' : 's') + ' in ' + file.name;
        review.innerHTML = candidateMarkup();
        bindReview();
      } catch (error) {
        status.textContent = error.message || 'Could not read this file. Try another file.';
      }
      fileInput.value = '';
    });
    function bindReview() {
      document.getElementById('skills-cancel')?.addEventListener('click', () => {
        candidates = []; pendingFile = '';
        document.getElementById('skills-review').innerHTML = '';
        document.getElementById('skills-file-status').textContent = 'Import cancelled';
      });
      document.getElementById('skills-add-selected')?.addEventListener('click', () => {
        const state = load();
        const selected = [...document.querySelectorAll('#skills-review input:checked')].map(input => candidates[Number(input.value)]);
        let added = 0;
        for (const name of selected) {
          if (!state.skills.some(skill => skill.name.toLowerCase() === name.toLowerCase())) {
            state.skills.push({ name, source: 'Résumé · ' + pendingFile });
            added++;
          }
        }
        state.resume = pendingFile;
        save(state);
        candidates = []; pendingFile = '';
        document.getElementById('skills-review').innerHTML = '';
        document.getElementById('skills-file-status').textContent = 'Last reviewed · ' + state.resume;
        updateList(state, added + ' skill' + (added === 1 ? '' : 's') + ' added');
      });
    }
    function updateList(state, message) {
      document.getElementById('skills-list').innerHTML = skillsMarkup(state);
      document.querySelector('.skills-count').textContent = state.skills.length;
      document.getElementById('skills-message').textContent = message;
    }
    bindReview();
    document.getElementById('skills-form')?.addEventListener('submit', event => {
      event.preventDefault();
      const input = document.getElementById('skills-input');
      const name = input.value.trim();
      if (!name) return;
      const state = load();
      if (state.skills.some(skill => skill.name.toLowerCase() === name.toLowerCase())) {
        document.getElementById('skills-message').textContent = 'That skill is already on your list.';
        return;
      }
      state.skills.push({ name, source: 'Added manually' });
      save(state); input.value = ''; updateList(state, name + ' added');
    });
    document.getElementById('skills-list')?.addEventListener('click', event => {
      const button = event.target.closest('[data-skill-remove]');
      if (!button) return;
      const state = load();
      const [removed] = state.skills.splice(Number(button.dataset.skillRemove), 1);
      save(state); updateList(state, removed.name + ' removed');
    });
  }
  window.profileSkills = { render, bind, read: () => load().skills.map(skill => skill.name) };
})();
