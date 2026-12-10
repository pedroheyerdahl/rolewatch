import { domainMessages } from './domain-messages';
import type { Messages } from './locale';

export const workspaceMessages = {
  ...domainMessages,
  'Account menu': ['Menu da conta', 'Menú de la cuenta'],
  '{name}, account menu': ['Menu da conta de {name}', 'Menú de la cuenta de {name}'],
  'Local workspace': ['Espaço de trabalho local', 'Espacio de trabajo local'],
  Theme: ['Tema', 'Tema'],
  System: ['Sistema', 'Sistema'],
  Light: ['Claro', 'Claro'],
  Dark: ['Escuro', 'Oscuro'],
  'Contact support': ['Falar com o suporte', 'Contactar con soporte'],
  'Log out': ['Sair', 'Cerrar sesión'],
  'The local workspace has no sign-in session': [
    'O espaço de trabalho local não exige login',
    'El espacio de trabajo local no requiere iniciar sesión',
  ],
  'Confirm your search preferences': [
    'Confirme suas preferências de busca',
    'Confirma tus preferencias de búsqueda',
  ],
  Schedule: ['Agendamento', 'Programación'],
  'Back to first search': ['Voltar à primeira busca', 'Volver a la primera búsqueda'],
  Settings: ['Configurações', 'Configuración'],
  'Skip to content': ['Ir para o conteúdo', 'Ir al contenido'],
  'Couldn’t load inbox counts.': [
    'Não foi possível carregar as contagens da caixa de entrada.',
    'No se pudieron cargar los totales de la bandeja de entrada.',
  ],
  'Job inbox': ['Caixa de entrada', 'Bandeja de entrada'],
  Skipped: ['Ignoradas', 'Omitidas'],
  'Screened out': ['Excluídas na triagem', 'Descartadas'],
  Admin: ['Administração', 'Administración'],
  'Expand navigation': ['Expandir navegação', 'Expandir navegación'],
  'Collapse navigation': ['Recolher navegação', 'Contraer navegación'],
  Workspace: ['Espaço de trabalho', 'Espacio de trabajo'],
  Menu: ['Menu', 'Menú'],
  'Close menu': ['Fechar menu', 'Cerrar menú'],
} as const satisfies Messages;
