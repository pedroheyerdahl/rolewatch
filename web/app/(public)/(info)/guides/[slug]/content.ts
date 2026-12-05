import type { GuideLanguage } from '../../../../../lib/public-site';

export const guideDate = '2026-12-05';

export const jobExamples = [
  {
    scope: 'Worldwide',
    employer: 'Canonical',
    role: 'Software Engineer, Sustaining Engineering',
    url: 'https://canonical.com/careers/3326693/linux-engineering-open-source-remote',
  },
  {
    scope: 'LATAM-only',
    employer: 'CodeRoad',
    role: 'Agentic AI Engineer',
    url: 'https://job-boards.greenhouse.io/coderoad/jobs/4406476009',
  },
  {
    scope: 'Remote - US',
    employer: 'Energy Solutions',
    role: 'Engineer I',
    url: 'https://job-boards.greenhouse.io/energysolutions/jobs/5265637007',
  },
] as const;

type GuideCopy = {
  language: string;
  languageLabel: string;
  title: string;
  description: string;
  intro: string;
  dateLabel: string;
  examplesTitle: string;
  labelHeading: string;
  evidenceHeading: string;
  examples: [string, string, string];
  examplesNote: string;
  checklistTitle: string;
  checklistIntro: string;
  checks: { title: string; detail: string }[];
  searchTitle: string;
  search: string;
  product: string;
  productLink: string;
};

export const guideCopy = {
  en: {
    language: 'English',
    languageLabel: 'Guide language',
    title: 'How to find international remote jobs you can do from your country',
    description:
      'Learn how to check which countries a remote job accepts, read common location labels, and confirm working hours and how the employer can hire you.',
    intro:
      'You can find a remote job that fits your experience and get as far as the application form before learning that the employer hires only in certain countries. To check earlier, start with the location on the employer’s own listing, then look for a list of eligible countries in the description or form. The wording in the location field is your first clue about whether you can do the job from where you live.',
    dateLabel: 'December 5, 2026',
    examplesTitle: 'What remote job location labels mean',
    labelHeading: 'Label',
    evidenceHeading: 'What to check in the posting',
    examples: [
      'Canonical labels the job “Home based – Worldwide.” Check for country exceptions, time-zone overlap, and required travel.',
      'CodeRoad limits this role to Latin America and asks where applicants live. If a regional listing names eligible countries, use that list.',
      'Energy Solutions lists this job as remote within the United States. If you live abroad, ask about an exception before applying.',
    ],
    examplesNote: 'Examples checked on the guide date. Employers can update or close the postings.',
    checklistTitle: 'What to confirm before applying',
    checklistIntro:
      'If the listing appears to cover your country, check whether you could take the job from where you live. The posting may answer some of these questions, and you can ask the recruiter about anything it leaves open.',
    checks: [
      {
        title: 'Location',
        detail:
          'Check where you would need to live and any work authorization the posting requires.',
      },
      {
        title: 'Hours',
        detail: 'Check how much overlap the team needs and whether you would work a fixed shift.',
      },
      {
        title: 'Hiring and pay',
        detail: 'Ask how the company hires in your country and what currency it pays in.',
      },
    ],
    searchTitle: 'Where to search',
    search:
      'To find more openings you could take from where you live, search for the job title together with your country, your region, or “remote worldwide.” Start with results that name a place where you can work, then open the employer’s listing to check the details.',
    product:
      'If you run the same search regularly, Rolewatch can find openings based on your experience, location, and preferences. For each match, it shows what the employer says about where you can work and what still needs confirmation.',
    productLink: 'See how Rolewatch works',
  },
  'pt-BR': {
    language: 'Português',
    languageLabel: 'Idioma do guia',
    title: 'Como encontrar vagas remotas internacionais que aceitam candidatos no Brasil',
    description:
      'Veja como identificar vagas remotas abertas ao Brasil, interpretar restrições de localização e confirmar se a empresa pode contratar você.',
    intro:
      'Uma vaga remota pode combinar com a sua experiência, e só na hora de preencher o formulário você descobre que a empresa contrata em determinados países. Antes de preencher seus dados, confira o campo de localização no anúncio original. Ele dá a primeira pista, e a lista de países aceitos pode aparecer na descrição da vaga ou no próprio formulário.',
    dateLabel: '5 de dezembro de 2026',
    examplesTitle: 'Como ler a localização no anúncio',
    labelHeading: 'Rótulo',
    evidenceHeading: 'O que conferir no anúncio',
    examples: [
      'A Canonical identifica a vaga como “Home based – Worldwide”. Confira possíveis exceções por país, exigências de horário e viagens.',
      'A CodeRoad limita a vaga à América Latina e pergunta onde a pessoa mora. Se um anúncio regional listar os países aceitos, confira se o Brasil está na lista.',
      'A Energy Solutions anuncia a vaga como remota dentro dos Estados Unidos. Se você mora no Brasil, confirme se há alguma exceção antes de se candidatar.',
    ],
    examplesNote:
      'Exemplos consultados na data do guia. As empresas podem atualizar ou encerrar os anúncios.',
    checklistTitle: 'O que confirmar antes de se candidatar',
    checklistIntro:
      'Se o anúncio indicar que a vaga aceita candidatos no Brasil, confira em que condições você poderia trabalhar daqui. Algumas respostas podem estar no anúncio. Leve as dúvidas que sobrarem à pessoa responsável pelo recrutamento.',
    checks: [
      {
        title: 'Residência',
        detail:
          'Confirme onde você precisa morar e se a vaga exige alguma autorização de trabalho.',
      },
      {
        title: 'Horário',
        detail: 'Confira quantas horas precisam coincidir com as da equipe e se o turno é fixo.',
      },
      {
        title: 'Contratação e pagamento',
        detail: 'Pergunte como a empresa contrata no Brasil e em que moeda o pagamento é feito.',
      },
    ],
    searchTitle: 'Onde buscar',
    search:
      'Para encontrar mais vagas abertas a quem mora no Brasil, combine o cargo em inglês com “remote Brazil”, “remote LATAM” ou “remote worldwide”. Comece pelos resultados que mencionam o Brasil ou uma região que inclua o país e abra o anúncio no site da empresa para conferir os detalhes.',
    product:
      'Se você faz essa busca com frequência, o Rolewatch pode encontrar vagas com base na sua experiência, localização e preferências. Em cada vaga, ele mostra o que a empresa informa sobre onde você pode trabalhar e o que ainda precisa ser confirmado.',
    productLink: 'Conheça o Rolewatch',
  },
  es: {
    language: 'Español',
    languageLabel: 'Idioma de la guía',
    title: 'Cómo encontrar empleos remotos internacionales desde Latinoamérica',
    description:
      'Aprende a identificar ofertas remotas abiertas a Latinoamérica y a comprobar si una empresa puede contratarte en el país donde vives.',
    intro:
      'Puede que encuentres una oferta remota que encaje con tu experiencia y solo al postularte descubras que la empresa limita la contratación a ciertos países. Antes de llenar el formulario, revisa el campo de ubicación en la oferta original. La descripción y las preguntas del formulario pueden precisar en qué países contrata la empresa.',
    dateLabel: '5 de diciembre de 2026',
    examplesTitle: 'Qué significan las etiquetas de ubicación',
    labelHeading: 'Etiqueta',
    evidenceHeading: 'Qué comprobar en la oferta',
    examples: [
      'Canonical describe el puesto como “Home based – Worldwide”. Revisa si hay excepciones por país, horarios comunes o viajes obligatorios.',
      'CodeRoad limita el puesto a Latinoamérica y pregunta dónde vive cada persona. Si la oferta enumera los países admitidos, comprueba si incluye el tuyo.',
      'Energy Solutions anuncia el puesto como remoto dentro de Estados Unidos. Si vives fuera del país, pregunta si hay excepciones antes de postularte.',
    ],
    examplesNote:
      'Ejemplos consultados en la fecha de la guía. Las empresas pueden actualizar o cerrar las ofertas.',
    checklistTitle: 'Qué confirmar antes de postularte',
    checklistIntro:
      'Si la oferta parece incluir tu país, comprueba en qué condiciones podrías trabajar desde allí. La propia oferta puede aclarar algunos puntos. Anota las dudas que queden para consultarlas con la persona encargada de la contratación.',
    checks: [
      {
        title: 'Residencia',
        detail: 'Confirma dónde tendrías que vivir y si la oferta exige algún permiso de trabajo.',
      },
      {
        title: 'Horario',
        detail: 'Comprueba cuántas horas deben coincidir con las del equipo y si el turno es fijo.',
      },
      {
        title: 'Contratación y pago',
        detail: 'Pregunta cómo contrata la empresa en tu país y en qué moneda paga.',
      },
    ],
    searchTitle: 'Dónde buscar',
    search:
      'Para encontrar más puestos abiertos a candidatos de tu país, busca el nombre del puesto en inglés junto al del país o con términos como “remote LATAM” y “remote worldwide”. Empieza por los resultados que mencionen tu país o una región que lo incluya y abre la oferta en el sitio de la empresa para comprobar los detalles.',
    product:
      'Si haces esta búsqueda con frecuencia, Rolewatch puede encontrar ofertas que se ajusten a tu experiencia, ubicación y preferencias. En cada oferta, te muestra lo que indica la empresa sobre dónde puedes trabajar y qué falta por confirmar.',
    productLink: 'Conoce Rolewatch',
  },
} satisfies Record<GuideLanguage, GuideCopy>;
