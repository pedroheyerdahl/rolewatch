import type { Metadata } from 'next';
import { openSignupEnabled, pilotEnabled } from '../../../auth-mode';
import { WorkspaceIcon } from '../../workspace-icon';

export const dynamic = 'force-dynamic';
export const metadata: Metadata = {
  title: 'Rolewatch | AI job search and matching',
  description: 'Rolewatch’s AI searches beyond job boards and screens openings for fit. Review your best matches and track applications in one inbox.',
};

export default function Welcome() {
  const pilot = pilotEnabled();

  return <main id="public-content" className="welcome" tabIndex={-1}>
    <div className="welcome-intro">
      <h1>Job hunt far beyond the usual boards. <em>Your best matches, all in one inbox.</em></h1>
      <p>Share your résumé and describe what you’re looking for in your next role. Rolewatch’s AI runs a deep, adaptive search to find and screen openings, so you can focus on applying to the roles that fit you best.</p>
      <a className="button-link" href={pilot ? '/sign-in' : '/'}>{pilot ? 'Find my matches' : 'Open workspace'}</a>
      {pilot && <p className="entry-note">{openSignupEnabled() ? 'Limited pilot places available.' : 'Invite-only during the pilot.'}</p>}
    </div>
    <article className="welcome-example" aria-labelledby="example-role">
      <div className="welcome-example-label"><WorkspaceIcon name="search" />Example AI match</div>
      <div className="welcome-example-body">
        <p>Northline Systems</p>
        <h2 id="example-role">Senior Data Platform Engineer</h2>
        <dl>
          <div>
            <dt><WorkspaceIcon name="check" />You can work from Brazil</dt>
            <dd>The posting allows remote work from Brazil and Latin America.</dd>
          </div>
          <div>
            <dt><WorkspaceIcon name="check" />Pay clears your minimum</dt>
            <dd>US$110k–140k a year published. Your minimum is US$95k.</dd>
          </div>
          <div>
            <dt><WorkspaceIcon name="check" />Your experience fits the work</dt>
            <dd>The posting asks for data pipelines and warehouse ownership. Both are in your profile.</dd>
          </div>
        </dl>
        <div className="welcome-example-fit">
          <h3>Confirm before applying</h3>
          <p>How much overlap with Pacific time does the team expect?</p>
        </div>
      </div>
    </article>
  </main>;
}
