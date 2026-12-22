import type { Metadata } from 'next';
import type { ReactNode } from 'react';

export const metadata: Metadata = {
  title: 'Consensus Sequencing | Bio Nexus',
  description: 'Focused reference/consensus workflow for compact sequencing analyses and teaching datasets.',
  openGraph: { title: 'Consensus Sequencing | Bio Nexus', description: 'Focused reference/consensus workflow for compact sequencing analyses and teaching datasets.' },
};

export default function Layout({ children }: { children: ReactNode }) {
  return children;
}
