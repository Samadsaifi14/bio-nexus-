import type { Metadata } from 'next';
import type { ReactNode } from 'react';

export const metadata: Metadata = {
  title: 'Utility Tools | Bio Nexus',
  description: 'Validation, formatting and common bioinformatics helpers.',
  openGraph: { title: 'Utility Tools | Bio Nexus', description: 'Validation, formatting and common bioinformatics helpers.' },
};

export default function Layout({ children }: { children: ReactNode }) {
  return children;
}
