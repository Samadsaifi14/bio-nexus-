import type { Metadata } from 'next';
import type { ReactNode } from 'react';

export const metadata: Metadata = {
  title: 'Structure Analysis | Bio Nexus',
  description: 'PDB structures with 3D visualization and structural quality context.',
  openGraph: { title: 'Structure Analysis | Bio Nexus', description: 'PDB structures with 3D visualization and structural quality context.' },
};

export default function Layout({ children }: { children: ReactNode }) {
  return children;
}
