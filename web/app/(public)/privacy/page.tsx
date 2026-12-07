import type { Metadata } from 'next';
import Link from 'next/link';
import { PublicInfo } from '../public-info';

export const metadata: Metadata = {
  title: 'Privacy | Rolewatch',
  description: 'How Rolewatch uses your résumé, profile, and job search information.',
};

export default function Privacy() {
  return (
    <PublicInfo>
      <h1>Privacy</h1>
      <p>
        Rolewatch uses your information to find jobs that fit your goals and help you track
        applications.
      </p>

      <section aria-labelledby="privacy-analytics">
        <h2 id="privacy-analytics">Landing page analytics</h2>
        <p>
          Rolewatch uses Umami to measure landing page visits, referring sites, campaign links,
          signup and invite button clicks, completed signups, and successful invite requests.
        </p>
      </section>

      <section aria-labelledby="privacy-account">
        <h2 id="privacy-account">Your account and workspace</h2>
        <p>
          Rolewatch records your email address when you request access or join. If you use a tagged
          link to request an invite, Rolewatch may also record where the link was shared. If you’re
          invited, Rolewatch shares your address with Resend to send the invitation. WorkOS handles
          sign-in. Rolewatch uses session cookies to keep you signed in and your browser remembers
          your appearance setting.
        </p>
        <p>
          Your workspace stores your profile, search preferences, saved jobs, application history,
          and feedback. Rolewatch also records account activity and service usage to operate the
          pilot and troubleshoot problems. Hosted workspaces are stored on Railway, and database
          backups can contain workspace information.
        </p>
      </section>

      <section aria-labelledby="privacy-search">
        <h2 id="privacy-search">Résumé import and AI search</h2>
        <p>
          When you import a résumé, Rolewatch extracts its text and sends it to OpenAI to draft your
          profile. This can include contact details in the file. In Profile, you can review and edit
          the draft before saving it, or enter your experience yourself.
        </p>
        <p>
          If you search before signing up, Rolewatch sends your target titles and optional work
          details to OpenAI to rank openings. Rolewatch temporarily keeps your extracted profile and
          search results so you can open them after signup. Unclaimed previews expire after 24
          hours.
        </p>
        <p>
          Rolewatch sends relevant profile and search information to OpenAI to suggest search
          targets and assess jobs. Recent applications and skips can inform later searches. When
          Rolewatch uses Exa for web search, it sends queries that can reflect preferences such as
          your target role and location.
        </p>
      </section>

      <section aria-labelledby="privacy-choices">
        <h2 id="privacy-choices">Your choices</h2>
        <p>
          Use Settings to update your profile and search preferences or pause automatic searches.
        </p>
        <p>
          <Link href="/contact">Contact Rolewatch</Link> with privacy questions or to ask for a
          copy, correction, or deletion of your data. When you email Rolewatch, Railway forwards
          your message to Gmail. Rolewatch uses the information you send to respond to your request.
        </p>
      </section>
    </PublicInfo>
  );
}
