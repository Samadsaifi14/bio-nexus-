import type { Metadata } from 'next';
import type { ReactNode } from 'react';

export const metadata: Metadata = {
  title: 'Phylogenetic Analysis | Bio Nexus',
  description: 'Tree inference and interactive visualization with branch/support evidence.',
  openGraph: { title: 'Phylogenetic Analysis | Bio Nexus', description: 'Tree inference and interactive visualization with branch/support evidence.' },
};

export default function Layout({ children }: { children: ReactNode }) {
  return children;
}
