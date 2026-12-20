// Deterministic hallucination guard (no LLM): keep a claim only if every evidence ID it cites
// was actually collected for THAT company; drop the rest and count them. Then build the
// company profiles and the fact-only comparison table, with evidence IDs replaced by URLs.
// Mode: run once for all items (receives the three company items).

const items = $input.all().map((i) => i.json);
const subject = items.find((i) => i.company.role === 'subject');
const competitors = items.filter((i) => i.company.role === 'competitor');
const ordered = [subject, ...competitors];
const labels = items[0].dimension_labels;

let kept = 0;
let dropped = 0;
const droppedExamples = [];
const allEvidence = [];

function clean(claims, byId, companyName) {
  const out = [];
  for (const c of claims || []) {
    const ids = [...new Set((c.evidence_ids || []).map(String))];
    if (ids.length && ids.every((id) => byId.has(id))) {
      out.push({ text: c.text, evidence_ids: ids, sources: ids.map((id) => byId.get(id).url), type: 'fact' });
      kept++;
    } else {
      dropped++;
      if (droppedExamples.length < 10) droppedExamples.push({ company: companyName, claim: c.text, cited: ids });
    }
  }
  return out;
}

const profiles = ordered.map((it) => {
  const byId = new Map(it.evidence.map((e) => [e.id, e]));
  allEvidence.push(...it.evidence);
  const dims = {};
  for (const key of Object.keys(labels)) {
    const d = (it.extraction.dimensions || {})[key] || { status: 'unavailable', claims: [] };
    const claims = d.status === 'available' ? clean(d.claims, byId, it.company.name) : [];
    dims[key] = { status: claims.length ? 'available' : 'unavailable', claims };
  }
  const sumIds = (it.extraction.summary?.evidence_ids || []).filter((id) => byId.has(id));
  return {
    name: it.company.name,
    role: it.company.role,
    website: it.company.website,
    summary: { text: it.extraction.summary?.text || '', sources: sumIds.map((id) => byId.get(id).url), evidence_ids: sumIds, type: 'fact' },
    dimensions: dims,
  };
});

const comparison_table = Object.entries(labels).map(([key, label]) => ({
  dimension: key,
  label: label.split(' (')[0],
  cells: profiles.map((p) => {
    const d = p.dimensions[key];
    return {
      company: p.name,
      status: d.status,
      summary: d.claims.map((c) => c.text).join(' '),
      sources: [...new Set(d.claims.flatMap((c) => c.sources))],
    };
  }),
}));

if (allEvidence.length === 0) {
  throw new Error('No public pages could be fetched for any of the three companies; cannot produce an evidence-backed report');
}

return [{
  json: {
    analysis_id: subject.analysis_id,
    priorities: subject.priorities,
    subject: { name: subject.company.name, website: subject.company.website, description: subject.company.description || null },
    competitors: competitors.map((c) => ({ name: c.company.name, website: c.company.website })),
    profiles,
    comparison_table,
    evidence: allEvidence.map(({ text, ...meta }) => meta),
    research_log: ordered.flatMap((it) => it.research_log),
    models: ordered.map((it) => it.model).filter(Boolean),
    validation: { claims_kept: kept, claims_dropped_unsupported: dropped, dropped_examples: droppedExamples },
  },
}];
