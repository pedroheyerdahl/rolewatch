import type { Messages } from './locale';

export const feedbackMessages = {
  Beta: ['Beta', 'Beta'],
  'Public beta': ['Beta público', 'Beta pública'],
  'Rolewatch is in beta.': ['O Rolewatch está em beta.', 'Rolewatch está en beta.'],
  'Rolewatch is in public beta.': [
    'O Rolewatch está em beta público.',
    'Rolewatch está en beta pública.',
  ],
  'Thanks for giving it a try. If something isn’t working as expected, we’d appreciate a quick note.':
    [
      'Obrigado por testar. Se algo não funcionar como esperado, conte pra gente.',
      'Gracias por probarlo. Si algo no funciona como esperabas, cuéntanos.',
    ],
  'Send feedback': ['Enviar feedback', 'Enviar comentarios'],
  'Dismiss beta notice': ['Fechar aviso do beta', 'Cerrar aviso de la beta'],
  'What went wrong, or what could work better?': [
    'O que deu errado ou poderia funcionar melhor?',
    '¿Qué falló o qué podría funcionar mejor?',
  ],
  Send: ['Enviar', 'Enviar'],
  'Sending…': ['Enviando…', 'Enviando…'],
  Cancel: ['Cancelar', 'Cancelar'],
  'Thanks, we got your feedback.': [
    'Obrigado, recebemos seu feedback.',
    'Gracias, recibimos tus comentarios.',
  ],
  'Enter a message of up to 2,000 characters.': [
    'Escreva uma mensagem de até 2.000 caracteres.',
    'Escribe un mensaje de hasta 2.000 caracteres.',
  ],
  'You’ve sent several messages. Please try again later.': [
    'Você já enviou várias mensagens. Tente novamente mais tarde.',
    'Ya enviaste varios mensajes. Inténtalo de nuevo más tarde.',
  ],
  'We couldn’t send your feedback. Try again.': [
    'Não foi possível enviar seu feedback. Tente novamente.',
    'No pudimos enviar tus comentarios. Inténtalo de nuevo.',
  ],
} as const satisfies Messages;

export const feedbackFailures = {
  invalid: 'Enter a message of up to 2,000 characters.',
  limited: 'You’ve sent several messages. Please try again later.',
  failed: 'We couldn’t send your feedback. Try again.',
} as const;
