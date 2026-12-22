import type { Metadata } from 'next';
import type { ReactNode } from 'react';

export const metadata: Metadata = {
  title: 'ADMET & Drug-likeness | Bio Nexus',
  description: 'Physicochemical, pharmacokinetic, structural-alert and toxicity-oriented evidence.',
  openGraph: { title: 'ADMET & Drug-likeness | Bio Nexus', description: 'Physicochemical, pharmacokinetic, structural-alert and toxicity-oriented evidence.' },
};

export default function Layout({ children }: { children: ReactNode }) {
  return children;
}
