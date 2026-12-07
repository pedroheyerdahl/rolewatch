import { EvidenceQuote } from 'rolewatch-web';

export function WithSource() {
  return (
    <div style={{ maxWidth: 520 }}>
      <EvidenceQuote
        evidence={{
          quote: '“This role is fully remote for candidates based anywhere in Latin America.”',
          fact_ids: ['loc-1'],
          source_url: 'https://jobs.example.com/northwind-health/senior-product-designer',
        }}
      />
    </div>
  );
}

export function WithoutSource() {
  return (
    <div style={{ maxWidth: 520 }}>
      <EvidenceQuote evidence={{ quote: '“5+ years designing B2B SaaS products, including design systems work.”', fact_ids: ['exp-2'] }} />
    </div>
  );
}

export function ScreeningDecision() {
  return (
    <div className="job-detail" style={{ maxWidth: 560 }}>
      <section className="screening-decision">
        <h3>Why this was screened out</h3>
        <small>Location eligibility</small>
        <p>The posting requires on-site work in Toronto, and your residence is Brazil.</p>
        <EvidenceQuote
          evidence={{
            quote: '“This position is based in our Toronto office, five days a week.”',
            fact_ids: ['loc-3'],
            source_url: 'https://jobs.example.com/tidewater-bank/engineering-manager-payments',
          }}
        />
        <EvidenceQuote evidence={{ quote: '“Candidates must be legally authorized to work in Canada.”', fact_ids: ['auth-1'] }} />
      </section>
    </div>
  );
}
