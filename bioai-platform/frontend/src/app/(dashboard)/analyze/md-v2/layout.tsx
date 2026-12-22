import type { Metadata } from 'next';
import type { ReactNode } from 'react';

export const metadata: Metadata = {
  title: 'Molecular Dynamics | Bio Nexus',
  description: 'Staged MD with structure QC, force-field gate, equilibration, production, trajectory QC and convergence evidence.',
  openGraph: { title: 'Molecular Dynamics | Bio Nexus', description: 'Staged MD with structure QC, force-field gate, equilibration, production, trajectory QC and convergence evidence.' },
};

export default function Layout({ children }: { children: ReactNode }) {
  return children;
}
