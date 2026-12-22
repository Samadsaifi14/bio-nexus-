import type { Metadata } from 'next';
import type { ReactNode } from 'react';

export const metadata: Metadata = {
  title: 'RNA-seq Analysis | Bio Nexus',
  description: 'GEO discovery, FASTQ quality control, reference alignment, raw counts and DESeq2 figures.',
  openGraph: { title: 'RNA-seq Analysis | Bio Nexus', description: 'GEO discovery, FASTQ quality control, reference alignment, raw counts and DESeq2 figures.' },
};

export default function Layout({ children }: { children: ReactNode }) {
  return children;
}
