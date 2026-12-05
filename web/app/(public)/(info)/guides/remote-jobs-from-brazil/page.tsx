import type { Metadata } from 'next';
import Link from 'next/link';
import { brazilRemoteJobsGuide, withInviteSource } from '../../../../../lib/public-site';

const title = 'Como encontrar vagas remotas internacionais que aceitam candidatos no Brasil';

export const metadata: Metadata = {
  title: `${title} | Rolewatch`,
  description:
    'Veja como identificar vagas remotas abertas ao Brasil, interpretar restrições de localização e confirmar se a empresa pode contratar você.',
  alternates: { canonical: brazilRemoteJobsGuide },
};

export default async function RemoteJobsFromBrazil({
  searchParams,
}: {
  searchParams: Promise<{ utm_source?: string | string[] }>;
}) {
  const { utm_source: source } = await searchParams;
  return (
    <article lang="pt-BR">
      <h1>{title}</h1>
      <p>
        Abra a vaga no site da empresa e procure a lista de países elegíveis. Vagas marcadas como
        <em> Worldwide</em> ou <em>LATAM</em> podem aceitar quem mora no Brasil. Confirme as
        exceções, o fuso horário exigido e a forma de contratação antes de se candidatar.
      </p>

      <section aria-labelledby="location-examples">
        <h2 id="location-examples">Como ler a localização no anúncio</h2>
        <p>
          <strong>Worldwide.</strong> A Canonical identifica a vaga de{' '}
          <a href="https://canonical.com/careers/3326693/linux-engineering-open-source-remote">
            Software Engineer, Sustaining Engineering
          </a>{' '}
          como <em>Home based – Worldwide</em>. É um bom sinal para quem mora no Brasil. Confira
          também as exigências de viagem e de horário.
        </p>
        <p>
          <strong>LATAM.</strong> Na vaga de{' '}
          <a href="https://job-boards.greenhouse.io/coderoad/jobs/4406476009">
            Agentic AI Engineer da CodeRoad
          </a>
          , o formulário pergunta se você está na América Latina e confirma que a vaga se limita à
          região. Confira se o anúncio ou o formulário lista os países aceitos. Algumas vagas
          regionais trazem uma lista mais curta.
        </p>
        <p>
          <strong>Remote – US.</strong> A Energy Solutions lista a vaga de{' '}
          <a href="https://job-boards.greenhouse.io/energysolutions/jobs/5265637007">Engineer I</a>{' '}
          como remota nos Estados Unidos. Se você pretende continuar morando no Brasil, esse rótulo
          indica uma restrição relevante mesmo para trabalho feito de casa.
        </p>
        <p>
          Exemplos consultados em 5 de dezembro de 2026. As empresas podem atualizar ou encerrar os
          anúncios.
        </p>
      </section>

      <section aria-labelledby="before-applying">
        <h2 id="before-applying">O que confirmar antes de se candidatar</h2>
        <p>
          <strong>Residência.</strong> Procure a regra de localização no anúncio e nas perguntas do
          formulário. Se o país não estiver claro, pergunte se você pode trabalhar permanentemente
          do Brasil.
        </p>
        <p>
          <strong>Horário.</strong> Confira as horas de sobreposição exigidas com a equipe. Um turno
          fixo e algumas horas de reuniões em comum têm impactos diferentes na sua rotina.
        </p>
        <p>
          <strong>Contratação e pagamento.</strong> Pergunte como a empresa contrata no Brasil e em
          que moeda o valor anunciado será pago. Esses detalhes podem mudar conforme o país e o tipo
          de vínculo.
        </p>
      </section>

      <section aria-labelledby="search-remote">
        <h2 id="search-remote">Onde buscar</h2>
        <p>
          Combine o cargo em inglês com termos como <em>remote Brazil</em>, <em>remote LATAM</em> e{' '}
          <em>remote worldwide</em>. Use os resultados para encontrar empresas e verifique cada vaga
          na página oficial de carreiras.
        </p>
        <p>
          O Rolewatch usa sua localização, experiência e preferências para buscar vagas e destacar o
          que ainda precisa ser confirmado.{' '}
          <Link href={withInviteSource('/', source || 'guide')}>Conheça o Rolewatch</Link>.
        </p>
      </section>
    </article>
  );
}
