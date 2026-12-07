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
          your appearance setting and whether you dismissed the beta notice.
        </p>
        <p>
          Your workspace stores your profile, search preferences, saved jobs, application history,
          and feedback. Rolewatch also records account activity and service usage to operate the
          pilot and troubleshoot problems. Hosted workspaces are stored on Railway, and database
          backups can contain workspace information.
        </p>
      </section>

      <section aria-labelledby="privacy-product-feedback">
        <h2 id="privacy-product-feedback">Product feedback</h2>
        <p>
          When you send feedback, Rolewatch stores your message and when you sent it so an
          administrator can review it. You can send feedback without an account.
        </p>
      </section>

      <section aria-labelledby="privacy-search">
        <h2 id="privacy-search">Résumé import and AI search</h2>
        <p>
          When you import a résumé, Rolewatch extracts its text and sends it to OpenAI to draft your
          profile. This can include contact details in the file. You can review and edit the draft
          before saving it. You can also enter your profile yourself.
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
