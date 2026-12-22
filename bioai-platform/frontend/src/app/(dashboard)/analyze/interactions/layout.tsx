import type { Metadata } from 'next';
import type { ReactNode } from 'react';

export const metadata: Metadata = {
  title: 'Protein Interactions | Bio Nexus',
  description: 'STRING-backed interaction networks and evidence channels.',
  openGraph: { title: 'Protein Interactions | Bio Nexus', description: 'STRING-backed interaction networks and evidence channels.' },
};

export default function Layout({ children }: { children: ReactNode }) {
  return children;
}
