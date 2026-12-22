import type { Metadata } from 'next';
import type { ReactNode } from 'react';

export const metadata: Metadata = {
  title: 'Guided Pipeline | Bio Nexus',
  description: 'A guided path through BioNexus: BLAST, UniProt, alignment, phylogenetics, domains, pathways and structure.',
  openGraph: { title: 'Guided Pipeline | Bio Nexus', description: 'A guided path through BioNexus: BLAST, UniProt, alignment, phylogenetics, domains, pathways and structure.' },
};

export default function Layout({ children }: { children: ReactNode }) {
  return children;
}
