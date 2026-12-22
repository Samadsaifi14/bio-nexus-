import type { Metadata } from 'next';
import type { ReactNode } from 'react';

export const metadata: Metadata = {
  title: 'Pathway Analysis | Bio Nexus',
  description: 'Pathway enrichment with gene membership and statistical evidence.',
  openGraph: { title: 'Pathway Analysis | Bio Nexus', description: 'Pathway enrichment with gene membership and statistical evidence.' },
};

export default function Layout({ children }: { children: ReactNode }) {
  return children;
}
