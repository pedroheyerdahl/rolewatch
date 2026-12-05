import type { Metadata } from 'next';
import { rolewatchRepository } from '../public-footer';
import { PublicInfo } from '../public-info';

export const metadata: Metadata = {
  title: 'Contact | Rolewatch',
  description: 'Get in touch with Rolewatch about your account, privacy, or feedback.',
};

export default function Contact() {
  return (
    <PublicInfo>
      <h1>Contact</h1>

      <section aria-labelledby="contact-private">
        <h2 id="contact-private">Account help and privacy</h2>
        <p>
          Email <a href="mailto:support@rolewatch.app">support@rolewatch.app</a> for sign-in help,
          privacy questions, or requests about your data. For account help, use the email address
          you sign in with.
        </p>
      </section>

      <section aria-labelledby="contact-feedback">
        <h2 id="contact-feedback">Bugs and feedback</h2>
        <p>
          Use <a href={`${rolewatchRepository}/issues`}>GitHub Issues</a> to report a bug or suggest
          an improvement. Issues are public. Keep account details and résumé content out of your
          report.
        </p>
      </section>
    </PublicInfo>
  );
}
