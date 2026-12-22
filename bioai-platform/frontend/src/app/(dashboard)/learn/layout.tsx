import type { Metadata } from 'next';
import type { ReactNode } from 'react';

export const metadata: Metadata = {
  title: 'Learn | Bio Nexus',
  description: 'Learn bioinformatics concepts behind BioNexus methods: BLAST, alignment, domains, phylogenetics and more.',
  openGraph: { title: 'Learn | Bio Nexus', description: 'Learn bioinformatics concepts behind BioNexus methods: BLAST, alignment, domains, phylogenetics and more.' },
};

export default function Layout({ children }: { children: ReactNode }) {
  return children;
}
