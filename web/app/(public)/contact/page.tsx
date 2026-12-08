import type { Metadata } from 'next';
import { FeedbackForm } from '../../../components/product-feedback';
import { translator } from '../../../lib/locale';
import { publicMessages } from '../public-messages';
import { getLocale } from '../../../lib/server-locale';
import { campaignQuery } from '../../../lib/public-site';
import { rolewatchRepository } from '../public-footer';
import { PublicInfo } from '../public-info';

export async function generateMetadata(): Promise<Metadata> {
  const locale = await getLocale();
  return {
    title: `${translator(locale, publicMessages)('Contact')} | Rolewatch`,
    description: {
      en: 'Get in touch with Rolewatch about your account, privacy, or feedback.',
      'pt-BR': 'Entre em contato com o Rolewatch sobre sua conta, privacidade ou sugestões.',
      es: 'Contacta con Rolewatch sobre tu cuenta, privacidad o sugerencias.',
    }[locale],
  };
}

export default async function Contact({ searchParams }: PageProps<'/contact'>) {
  const locale = await getLocale();
  const [accountHeading, emailLead, emailHelp, feedbackHeading, issuesLead, issuesHelp] = {
    en: [
      'Account help and privacy',
      'Email',
      'for sign-in help, privacy questions, or requests about your data. For account help, use the email address you sign in with.',
      'Bugs and feedback',
      'Use',
      'to report a bug or suggest an improvement. Issues are public. Keep account details and résumé content out of your report.',
    ],
    'pt-BR': [
      'Ajuda com a conta e privacidade',
      'Envie um email para',
      'para receber ajuda para entrar, tirar dúvidas sobre privacidade ou fazer solicitações sobre seus dados. Para ajuda com a conta, use o email com que você entra.',
      'Erros e sugestões',
      'Use o',
      'para relatar um erro ou sugerir uma melhoria. As publicações são públicas. Não inclua dados da conta nem conteúdo do currículo no relato.',
    ],
    es: [
      'Ayuda con la cuenta y privacidad',
      'Escribe a',
      'para recibir ayuda para iniciar sesión, hacer consultas de privacidad o solicitar algo sobre tus datos. Para recibir ayuda con la cuenta, usa el correo con el que inicias sesión.',
      'Errores y sugerencias',
      'Usa',
      'para informar de un error o sugerir una mejora. Las publicaciones son públicas. No incluyas datos de tu cuenta ni contenido de tu currículum.',
    ],
  }[locale];
  return (
    <PublicInfo campaign={campaignQuery(await searchParams)}>
      <h1>{translator(locale, publicMessages)('Contact')}</h1>
      <section aria-labelledby="contact-private">
        <h2 id="contact-private">{accountHeading}</h2>
        <p>
          {emailLead} <a href="mailto:support@rolewatch.app">support@rolewatch.app</a> {emailHelp}
        </p>
      </section>
      <section aria-labelledby="contact-feedback">
        <h2 id="contact-feedback">{feedbackHeading}</h2>
        <p>
          {issuesLead} <a href={`${rolewatchRepository}/issues`}>GitHub Issues</a> {issuesHelp}
        </p>
        <FeedbackForm />
      </section>
    </PublicInfo>
  );
}
