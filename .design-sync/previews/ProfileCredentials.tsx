import { useState } from 'react';
import { ProfileCredentials } from 'rolewatch-web';

function Frame({ children }: { children: React.ReactNode }) {
  return (
    <section className="page-section profile-page" style={{ maxWidth: 720 }}>
      <form className="profile-editor-form">
        <fieldset className="form-controls">{children}</fieldset>
      </form>
    </section>
  );
}

export function Education() {
  const [records, setRecords] = useState([
    { id: 'e1', name: 'B.Des. Industrial Design', organization: 'Universidade de São Paulo', period: '2012 – 2016' },
    { id: 'e2', name: 'Interaction Design Specialization', organization: 'UC San Diego', period: '2018' },
  ]);
  return (
    <Frame>
      <ProfileCredentials type="education" records={records} onChange={setRecords} />
    </Frame>
  );
}

export function Certifications() {
  const [records, setRecords] = useState([
    { id: 'c1', name: 'Certified Usability Analyst (CUA)', organization: 'Human Factors International', period: 'Issued Apr 2021' },
  ]);
  return (
    <Frame>
      <ProfileCredentials type="certifications" records={records} onChange={setRecords} />
    </Frame>
  );
}

export function EmptyCertifications() {
  const [records, setRecords] = useState<{ id: string; name: string; organization: string; period: string }[]>([]);
  return (
    <Frame>
      <ProfileCredentials type="certifications" records={records} onChange={setRecords} />
    </Frame>
  );
}
