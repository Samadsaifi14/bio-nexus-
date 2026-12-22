import type { Metadata } from 'next';
import type { ReactNode } from 'react';

export const metadata: Metadata = {
  title: 'NGS Analysis | Bio Nexus',
  description: 'Sequencing analysis workflows with quality checks and traceable results.',
  openGraph: { title: 'NGS Analysis | Bio Nexus', description: 'Sequencing analysis workflows with quality checks and traceable results.' },
};

export default function Layout({ children }: { children: ReactNode }) {
  return children;
}
