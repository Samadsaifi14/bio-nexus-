import type { Metadata } from 'next';
import type { ReactNode } from 'react';

export const metadata: Metadata = {
  title: 'Analysis Methods | Bio Nexus',
  description: '25 bioinformatics analysis methods on one platform: sequence, structure, docking, NGS/RNA-seq and utilities with traceable evidence.',
  openGraph: { title: 'Analysis Methods | Bio Nexus', description: '25 bioinformatics analysis methods on one platform: sequence, structure, docking, NGS/RNA-seq and utilities with traceable evidence.' },
};

export default function Layout({ children }: { children: ReactNode }) {
  return children;
}
