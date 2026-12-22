import type { Metadata } from 'next';
import type { ReactNode } from 'react';

export const metadata: Metadata = {
  title: 'Function Evidence & Functional Hints | Bio Nexus',
  description: 'Explore source-linked annotations and clearly labelled functional hints.',
  openGraph: { title: 'Function Evidence & Functional Hints | Bio Nexus', description: 'Explore source-linked annotations and clearly labelled functional hints.' },
};

export default function Layout({ children }: { children: ReactNode }) {
  return children;
}
