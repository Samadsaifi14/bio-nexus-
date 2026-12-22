import type { Metadata } from 'next';
import type { ReactNode } from 'react';

export const metadata: Metadata = {
  title: 'Dashboard | Bio Nexus',
  description: 'Your BioNexus workspace overview: recent analyses, jobs and next steps.',
  openGraph: { title: 'Dashboard | Bio Nexus', description: 'Your BioNexus workspace overview: recent analyses, jobs and next steps.' },
};

export default function Layout({ children }: { children: ReactNode }) {
  return children;
}
