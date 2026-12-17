export type AgentId = 'parth' | 'nala';

export type SuggestionIcon =
  | 'compare'
  | 'notes'
  | 'framework'
  | 'challenge'
  | 'package'
  | 'bug'
  | 'review'
  | 'workflow';

export interface Suggestion {
  icon: SuggestionIcon;
  title: string;
  description: string;
  prompt: string;
}

export interface AgentMeta {
  id: AgentId;
  name: string;
  monogram: string;
  role: string;
  tagline: string;
  description: string;
  greeting: string;
  subgreeting: string;
  suggestions: Suggestion[];
  shortcut: string;
}

export const AGENTS: Record<AgentId, AgentMeta> = {
  parth: {
    id: 'parth',
    name: 'PARTH',
    monogram: 'P',
    role: 'Reasoning & research',
    tagline: 'Reasoning',
    description:
      'Thinks in trade-offs, evidence, and structure. Best for research synthesis, decisions, and explaining the why.',
    greeting: 'What should we reason through?',
    subgreeting:
      'PARTH works through trade-offs, evidence, and structure. Bring a question, a decision, or a pile of notes.',
    shortcut: 'Ctrl 1',
    suggestions: [
      {
        icon: 'compare',
        title: 'Weigh options',
        description: 'Compare a sidecar with HTTP/SSE',
        prompt:
          'Compare the trade-offs between a local sidecar and an HTTP/SSE backend for the PARTH and NALA runtime.',
      },
      {
        icon: 'notes',
        title: 'Synthesize notes',
        description: 'Turn raw notes into a clear brief',
        prompt:
          'Turn my architecture notes into a concise brief with three key takeaways and one open question.',
      },
      {
        icon: 'framework',
        title: 'Decision framework',
        description: 'Turn a fuzzy choice into criteria',
        prompt:
          'Help me build a decision framework for choosing which agent should own a task.',
      },
      {
        icon: 'challenge',
        title: 'Stress-test an idea',
        description: 'Find weak assumptions early',
        prompt:
          'Challenge my assumptions about shipping a desktop AI assistant with a mock-first backend.',
      },
    ],
  },
  nala: {
    id: 'nala',
    name: 'NALA',
    monogram: 'N',
    role: 'Engineering & tools',
    tagline: 'Engineering',
    description:
      'Works close to the code: builds, debugging, tooling, and automation, with every action kept explicit.',
    greeting: 'What are we building today?',
    subgreeting:
      'NALA works close to the code: builds, debugging, tooling, and automation, with every action kept explicit.',
    shortcut: 'Ctrl 2',
    suggestions: [
      {
        icon: 'package',
        title: 'Plan a release',
        description: 'A repeatable Tauri build pipeline',
        prompt:
          'Outline a repeatable Windows release pipeline for a Tauri 2 desktop app, including build checks and installer output.',
      },
      {
        icon: 'bug',
        title: 'Debug a build',
        description: 'Work through a toolchain error',
        prompt:
          'Help me debug a Rust linker error on Windows where the GNU toolchain reports too many exported symbols.',
      },
      {
        icon: 'review',
        title: 'Review a component',
        description: 'Layout, state, and accessibility',
        prompt:
          'Review a React chat interface for layout, state, and accessibility issues. List the highest-impact fixes first.',
      },
      {
        icon: 'workflow',
        title: 'Automate a workflow',
        description: 'Script a repetitive task',
        prompt:
          'Design a small script that rebuilds the frontend, embeds it in the Tauri binary, and launches the app.',
      },
    ],
  },
};

export const AGENT_ORDER: AgentId[] = ['parth', 'nala'];

export function isAgentId(value: unknown): value is AgentId {
  return value === 'parth' || value === 'nala';
}
