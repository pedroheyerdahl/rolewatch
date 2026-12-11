import type { Metadata } from 'next';
import Link from 'next/link';
import { googleAdsSignupSettings } from '../../../lib/google-ads';
import { translator } from '../../../lib/locale';
import { publicMessages } from '../public-messages';
import { getLocale } from '../../../lib/server-locale';
import { campaignPath, campaignQuery, landingPaths } from '../../../lib/public-site';
import { PublicInfo } from '../public-info';

export async function generateMetadata(): Promise<Metadata> {
  const locale = await getLocale();
  return {
    title: `${translator(locale, publicMessages)('Privacy')} | Rolewatch`,
    description: {
      en: 'How Rolewatch uses your résumé, profile, and job search information.',
      'pt-BR': 'Como o Rolewatch usa seu currículo, perfil e informações de busca de emprego.',
      es: 'Cómo usa Rolewatch tu currículum, perfil e información de búsqueda de empleo.',
    }[locale],
  };
}

export default async function Privacy({ searchParams }: PageProps<'/privacy'>) {
  const locale = await getLocale();
  const campaign = campaignQuery(await searchParams);
  const c = {
    en: {
      intro:
        'Rolewatch uses your information to find jobs that fit your goals and help you track applications.',
      analytics: 'Landing and guide page analytics',
      analyticsText:
        'Rolewatch uses Umami to measure landing and guide page visits, referring sites, campaign links, signup and invite button clicks, completed signups and, when a guide led to one, which guide, and successful invite requests.',
      adsText:
        'When you click a Google ad for the Brazil guide, Rolewatch uses cookies to measure whether you complete signup and reports that event to Google Ads.',
      analyticsOff: 'Turn off analytics in this browser',
      account: 'Your account and workspace',
      accountText:
        'Rolewatch records your email address when you request access or join. If you use a tagged link to request an invite, Rolewatch may also record where the link was shared. If you’re invited, Rolewatch shares your address with Resend to send the invitation. WorkOS handles sign-in. Rolewatch uses session cookies to keep you signed in and your browser remembers your appearance setting and whether you dismissed the beta notice.',
      workspace:
        'Your workspace stores your profile, search preferences, saved jobs, application history, and feedback. Rolewatch also records account activity and service usage to operate the pilot and troubleshoot problems. Hosted workspaces are stored on Railway, and database backups can contain workspace information.',
      feedback: 'Product feedback',
      feedbackText:
        'When you send feedback, Rolewatch stores your message and when you sent it so an administrator can review it. You can send feedback without an account.',
      search: 'Résumé import and AI search',
      resume:
        'When you import a résumé, Rolewatch extracts its text and sends it to OpenAI to draft your profile. This can include contact details in the file. You can review and edit the draft before saving it. You can also enter your profile yourself.',
      preview:
        'Before you sign up, you can preview your matches. Cloudflare Turnstile checks that you’re a person. Rolewatch keeps your answers, and the profile drafted from a résumé you upload, for one day so your account can start with them, then deletes them.',
      searchText:
        'Rolewatch sends relevant profile and search information to OpenAI to suggest search targets and assess jobs. Recent applications and skips can inform later searches. When Rolewatch uses Exa for web search, it sends queries that can reflect preferences such as your target role and location. When an administrator replays title screening with Jev, Rolewatch sends job titles, job descriptions, and search preferences to Jev through Vercel AI Gateway.',
      choices: 'Your choices',
      settings:
        'Use Settings to update your profile and search preferences or pause automatic searches.',
      contact: 'Contact Rolewatch',
      contactText:
        'with privacy questions or to ask for a copy, correction, or deletion of your data. When you email Rolewatch, Railway forwards your message to Gmail. Rolewatch uses the information you send to respond to your request.',
    },
    'pt-BR': {
      intro:
        'O Rolewatch usa suas informações para encontrar vagas alinhadas aos seus objetivos e ajudar você a acompanhar candidaturas.',
      analytics: 'Análise da página inicial e dos guias',
      analyticsText:
        'O Rolewatch usa o Umami para medir visitas à página inicial e aos guias, sites de origem, links de campanha, cliques nos botões de cadastro e convite, cadastros concluídos e, quando um guia levou ao cadastro, qual foi, e solicitações de convite enviadas com sucesso.',
      adsText:
        'Quando você clica em um anúncio do Google para o guia do Brasil, o Rolewatch usa cookies para medir se você conclui o cadastro e informa esse evento ao Google Ads.',
      analyticsOff: 'Desativar a análise de visitas neste navegador',
      account: 'Sua conta e espaço de trabalho',
      accountText:
        'O Rolewatch registra seu email quando você solicita acesso ou participa. Se usar um link identificado para solicitar convite, o Rolewatch também pode registrar onde o link foi compartilhado. Se você receber um convite, o Rolewatch compartilha seu email com a Resend para enviá-lo. O WorkOS gerencia a entrada. O Rolewatch usa cookies de sessão para manter você conectado, e seu navegador lembra sua configuração de aparência e se você fechou o aviso do beta.',
      workspace:
        'Seu espaço de trabalho armazena seu perfil, preferências de busca, vagas salvas, histórico de candidaturas e feedback. O Rolewatch também registra atividade da conta e uso do serviço para operar o piloto e solucionar problemas. Os espaços de trabalho são hospedados na Railway, e backups do banco de dados podem conter essas informações.',
      feedback: 'Feedback sobre o Rolewatch',
      feedbackText:
        'Quando você envia feedback, o Rolewatch guarda sua mensagem e o horário do envio para que um administrador possa revisar. Você pode enviar feedback sem ter uma conta.',
      search: 'Importação de currículo e busca com IA',
      resume:
        'Quando você importa um currículo, o Rolewatch extrai o texto e o envia à OpenAI para criar um rascunho do seu perfil. Isso pode incluir os dados de contato presentes no arquivo. Você pode revisar e editar o rascunho antes de salvá-lo. Também pode preencher seu perfil por conta própria.',
      preview:
        'Antes de criar sua conta, você pode ver uma prévia das suas vagas. O Cloudflare Turnstile confirma que você é uma pessoa. O Rolewatch guarda suas respostas, e o perfil criado a partir de um currículo enviado, por um dia para que sua conta comece com elas, e depois as apaga.',
      searchText:
        'O Rolewatch envia informações relevantes do perfil e da busca à OpenAI para sugerir onde procurar e avaliar vagas. Candidaturas e vagas ignoradas recentemente podem orientar buscas futuras. Quando usa a Exa para pesquisar na web, o Rolewatch envia consultas que podem refletir preferências como cargo e localização desejados. Quando um administrador refaz a triagem de títulos com o Jev, o Rolewatch envia ao Jev, pelo Vercel AI Gateway, títulos e descrições de vagas e preferências de busca.',
      choices: 'Suas opções',
      settings:
        'Use Configurações para atualizar seu perfil e suas preferências de busca ou pausar buscas automáticas.',
      contact: 'Entre em contato com o Rolewatch',
      contactText:
        'para tirar dúvidas sobre privacidade ou solicitar uma cópia, correção ou exclusão dos seus dados. Quando você envia um email ao Rolewatch, a Railway encaminha sua mensagem ao Gmail. O Rolewatch usa as informações enviadas para responder à solicitação.',
    },
    es: {
      intro:
        'Rolewatch usa tu información para encontrar empleos acordes con tus objetivos y ayudarte a seguir tus postulaciones.',
      analytics: 'Análisis de la página principal y las guías',
      analyticsText:
        'Rolewatch usa Umami para medir visitas a la página principal y a las guías, sitios de origen, enlaces de campaña, clics en los botones de registro e invitación, registros completados y, cuando una guía llevó al registro, cuál fue, y solicitudes de invitación enviadas correctamente.',
      adsText:
        'Cuando haces clic en un anuncio de Google para la guía de Brasil, Rolewatch usa cookies para medir si completas el registro e informa de ese evento a Google Ads.',
      analyticsOff: 'Desactivar la medición en este navegador',
      account: 'Tu cuenta y espacio de trabajo',
      accountText:
        'Rolewatch registra tu correo cuando solicitas acceso o te unes. Si usas un enlace etiquetado para solicitar una invitación, Rolewatch también puede registrar dónde se compartió. Si recibes una invitación, Rolewatch comparte tu dirección con Resend para enviarla. WorkOS gestiona el inicio de sesión. Rolewatch usa cookies de sesión para mantener tu sesión activa y tu navegador recuerda tu configuración de apariencia y si cerraste el aviso de la beta.',
      workspace:
        'Tu espacio de trabajo almacena tu perfil, preferencias de búsqueda, empleos guardados, historial de postulaciones y comentarios. Rolewatch también registra la actividad de la cuenta y el uso del servicio para operar el piloto y resolver problemas. Los espacios de trabajo están alojados en Railway, y las copias de seguridad de la base de datos pueden contener su información.',
      feedback: 'Comentarios sobre Rolewatch',
      feedbackText:
        'Cuando envías comentarios, Rolewatch guarda tu mensaje y cuándo lo enviaste para que un administrador pueda revisarlo. Puedes enviar comentarios sin tener una cuenta.',
      search: 'Importación de currículum y búsqueda con IA',
      resume:
        'Cuando importas un currículum, Rolewatch extrae su texto y lo envía a OpenAI para crear un borrador de tu perfil. Esto puede incluir los datos de contacto del archivo. Puedes revisar y editar el borrador antes de guardarlo. También puedes completar tu perfil tú mismo.',
      preview:
        'Antes de crear tu cuenta, puedes ver una vista previa de tus empleos. Cloudflare Turnstile confirma que eres una persona. Rolewatch guarda tus respuestas, y el perfil creado a partir de un currículum que subas, durante un día para que tu cuenta empiece con ellas, y luego las borra.',
      searchText:
        'Rolewatch envía información relevante del perfil y la búsqueda a OpenAI para sugerir dónde buscar y evaluar empleos. Las postulaciones y los empleos descartados recientemente pueden orientar búsquedas posteriores. Cuando usa Exa para buscar en la web, Rolewatch envía consultas que pueden reflejar preferencias como el puesto y la ubicación deseados. Cuando un administrador repite el filtrado de títulos con Jev, Rolewatch envía a Jev mediante Vercel AI Gateway títulos y descripciones de ofertas y preferencias de búsqueda.',
      choices: 'Tus opciones',
      settings:
        'Usa Configuración para actualizar tu perfil y preferencias de búsqueda o pausar las búsquedas automáticas.',
      contact: 'Contacta con Rolewatch',
      contactText:
        'para consultar sobre privacidad o pedir una copia, corrección o eliminación de tus datos. Cuando envías un correo a Rolewatch, Railway lo reenvía a Gmail. Rolewatch usa la información que envías para responder a tu solicitud.',
    },
  }[locale];
  return (
    <PublicInfo campaign={campaign}>
      <h1>{translator(locale, publicMessages)('Privacy')}</h1>
      <p>{c.intro}</p>
      <section aria-labelledby="privacy-analytics">
        <h2 id="privacy-analytics">{c.analytics}</h2>
        <p>{c.analyticsText}</p>
        {googleAdsSignupSettings() && (
          <>
            <p>{c.adsText}</p>
            <p>
              <a href={`${landingPaths[locale]}?analytics=off`}>{c.analyticsOff}</a>
            </p>
          </>
        )}
      </section>
      <section aria-labelledby="privacy-account">
        <h2 id="privacy-account">{c.account}</h2>
        <p>{c.accountText}</p>
        <p>{c.workspace}</p>
      </section>
      <section aria-labelledby="privacy-product-feedback">
        <h2 id="privacy-product-feedback">{c.feedback}</h2>
        <p>{c.feedbackText}</p>
      </section>
      <section aria-labelledby="privacy-search">
        <h2 id="privacy-search">{c.search}</h2>
        <p>{c.resume}</p>
        <p>{c.preview}</p>
        <p>{c.searchText}</p>
      </section>
      <section aria-labelledby="privacy-choices">
        <h2 id="privacy-choices">{c.choices}</h2>
        <p>{c.settings}</p>
        <p>
          <Link href={campaignPath('/contact', campaign)}>{c.contact}</Link> {c.contactText}
        </p>
      </section>
    </PublicInfo>
  );
}
