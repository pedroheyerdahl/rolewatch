export default function PublicLayout({ children }: { children: React.ReactNode }) {
  return <div className="public-shell">
    <a className="skip-link" href="#public-content">Skip to content</a>
    <header className="public-header">
      <a className="brand" href="/welcome"><span className="brand-mark" aria-hidden="true">◎</span>Rolewatch</a>
    </header>
    {children}
  </div>;
}
