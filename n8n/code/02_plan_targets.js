// Stop here if the request was rejected; otherwise fan out to one item per company.
const first = $input.first().json;
if (!first.accepted) return [];

const req = first.request;
const companies = [
  { role: 'subject', prefix: 'S', name: req.company.name, website: req.company.website, description: req.company.description },
  { role: 'competitor', prefix: 'A', name: req.competitors[0].name, website: req.competitors[0].website },
  { role: 'competitor', prefix: 'B', name: req.competitors[1].name, website: req.competitors[1].website },
];
return companies.map((company) => ({ json: { analysis_id: req.analysis_id, priorities: req.priorities, company } }));
