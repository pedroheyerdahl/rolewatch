import type { Metadata } from 'next';
import { getLocale } from '../../../lib/server-locale';
import { campaignQuery } from '../../../lib/public-site';
import { PublicInfo } from '../public-info';

const copy = {
  en: {
    title: 'Rolewatch crawler',
    description: 'What the Rolewatch crawler reads, how it identifies itself, and how to reach us.',
    intro:
      'Rolewatch reads public job postings from employer career sites and applicant tracking systems so job seekers can find openings that fit them. It reads only published postings, never personal data, and links people back to each employer’s own page to apply.',
    identity: 'How it identifies itself',
    userAgent: 'Every request sends the user agent',
    signature:
      'Requests carry a Web Bot Auth signature (RFC 9421, Ed25519) with Signature-Agent "https://rolewatch.app". The public keys are at',
    behavior: 'How it behaves',
    robots:
      'It reads career-site pages only where robots.txt allows them for the rolewatch token or the wildcard group, and otherwise reads the job APIs that applicant tracking systems publish for career sites. It reads each site at a slow, steady pace, backs off when a site asks it to wait, and rereads a posting only to check whether it is still open.',
    contact: 'Contact',
    contactText: 'To ask about the crawler or limit how it reads your site, email',
  },
  'pt-BR': {
    title: 'Robô do Rolewatch',
    description: 'O que o robô do Rolewatch lê, como ele se identifica e como falar com a gente.',
    intro:
      'O Rolewatch lê vagas públicas em sites de carreira de empresas e sistemas de recrutamento para que pessoas em busca de emprego encontrem vagas que combinem com elas. Ele lê apenas vagas publicadas, nunca dados pessoais, e leva as pessoas de volta à página da própria empresa para se candidatar.',
    identity: 'Como ele se identifica',
    userAgent: 'Toda requisição envia o user agent',
    signature:
      'As requisições levam uma assinatura Web Bot Auth (RFC 9421, Ed25519) com Signature-Agent "https://rolewatch.app". As chaves públicas estão em',
    behavior: 'Como ele se comporta',
    robots:
      'Ele lê páginas de sites de carreira só onde o robots.txt permite para o token rolewatch ou para o grupo geral e, fora isso, lê as APIs de vagas que os sistemas de recrutamento publicam para os sites de carreira. Ele lê cada site em ritmo lento e constante, espera quando o site pede e só relê uma vaga para conferir se ela continua aberta.',
    contact: 'Contato',
    contactText: 'Para perguntar sobre o robô ou limitar como ele lê seu site, escreva para',
  },
  es: {
    title: 'Rastreador de Rolewatch',
    description: 'Qué lee el rastreador de Rolewatch, cómo se identifica y cómo contactarnos.',
    intro:
      'Rolewatch lee ofertas de empleo públicas en sitios de empleo de empresas y sistemas de reclutamiento para que quienes buscan trabajo encuentren ofertas que encajen con ellos. Solo lee ofertas publicadas, nunca datos personales, y lleva a las personas de vuelta a la página de cada empresa para postularse.',
    identity: 'Cómo se identifica',
    userAgent: 'Cada solicitud envía el user agent',
    signature:
      'Las solicitudes llevan una firma Web Bot Auth (RFC 9421, Ed25519) con Signature-Agent "https://rolewatch.app". Las claves públicas están en',
    behavior: 'Cómo se comporta',
    robots:
      'Lee páginas de sitios de empleo solo donde robots.txt lo permite para el token rolewatch o el grupo general y, por lo demás, lee las API de ofertas que los sistemas de reclutamiento publican para los sitios de empleo. Lee cada sitio a un ritmo lento y constante, espera cuando el sitio lo pide y solo vuelve a leer una oferta para comprobar si sigue abierta.',
    contact: 'Contacto',
    contactText: 'Para preguntar por el rastreador o limitar cómo lee tu sitio, escribe a',
  },
};

const directory = '/.well-known/http-message-signatures-directory';

export async function generateMetadata(): Promise<Metadata> {
  const c = copy[await getLocale()];
  return { title: `${c.title} | Rolewatch`, description: c.description };
}

export default async function Crawler({ searchParams }: PageProps<'/crawler'>) {
  const c = copy[await getLocale()];
  return (
    <PublicInfo campaign={campaignQuery(await searchParams)}>
      <h1>{c.title}</h1>
      <p>{c.intro}</p>
      <section aria-labelledby="crawler-identity">
        <h2 id="crawler-identity">{c.identity}</h2>
        <p>
          {c.userAgent} <code>rolewatch (+https://rolewatch.app/crawler)</code>.
        </p>
        <p>
          {c.signature} <a href={directory}>{`https://rolewatch.app${directory}`}</a>.
        </p>
      </section>
      <section aria-labelledby="crawler-behavior">
        <h2 id="crawler-behavior">{c.behavior}</h2>
        <p>{c.robots}</p>
      </section>
      <section aria-labelledby="crawler-contact">
        <h2 id="crawler-contact">{c.contact}</h2>
        <p>
          {c.contactText} <a href="mailto:support@rolewatch.app">support@rolewatch.app</a>.
        </p>
      </section>
    </PublicInfo>
  );
}
