(() => {
  const words = value => value.toLowerCase().normalize('NFKC').match(/[\p{L}\p{N}+#]+/gu) || [];
  const normalized = value => ' '+words(value).join(' ')+' ';
  const contains = (haystack, phrase) => words(phrase).length > 0 && haystack.includes(normalized(phrase));
  function apply(jobs, edits) {
    const brief=window.roleBrief.read();
    const skills=new Set(window.profileSkills.read().map(normalized));
    return jobs.map(job => {
      const evaluation=window.roleBrief.evaluate(job);
      const fields=normalized([job.title,...job.workFocus].join(' | '));
      const posting=normalized([job.title,job.description,...job.workFocus].join(' | '));
      const excludedWork=brief.avoid.filter(term=>contains(fields,term));
      const desired=brief.desired.filter(term=>contains(posting,term));
      const titles=brief.titles.filter(term=>contains(normalized(job.title),term));
      const knownSkills=job.skills.filter(skill=>skills.has(normalized(skill)));
      const missing=job.skills.filter(skill=>!skills.has(normalized(skill)));
      const eligibility=evaluation.location==='excluded'||evaluation.authorization==='excluded'?'Excluded':
        evaluation.location==='unknown'||evaluation.authorization==='unknown'?'Unclear':'Confirmed';
      const localEmployer=job.employerCountry===brief.residence;
      const hqExcluded=brief.employerPreference==='exclude-local'&&localEmployer;
      const screened=hqExcluded||eligibility==='Excluded'||evaluation.pay==='excluded'||excludedWork.length>0;
      const automaticQueue=screened?'screened':'inbox';
      const queue=['screened','inbox'].includes(job.queue)?automaticQueue:job.queue;
      const reason=[...(hqExcluded?['This employer is headquartered in your country of residence.']:[]),...evaluation.reasons,...excludedWork.map(term=>'Excluded focus in your search brief: '+term)].join(' ');
      const changes=edits[job.id]||{};
      return {...job,queue,...changes,eligibility,evaluation,knownSkills,missing,desired,titles,automaticQueue,
        reason,originalReason:changes.originalReason || (job.queue==='screened'?job.reason:''),
        rank:Number(brief.employerPreference==='abroad'&&job.employerCountry&&!localEmployer)*2+titles.length*4+desired.length*3+knownSkills.length+Number(brief.targetAnnual>0&&job.payMaxAnnual>=brief.targetAnnual),
        residence:brief.residence};
    });
  }
  window.previewMatch={apply};
})();
