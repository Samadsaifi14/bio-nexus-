import type { Metadata } from 'next';
import Link from 'next/link';

export const metadata: Metadata = {
  title: 'Page not found',
  description: 'This BioNexus page does not exist. Browse the analysis methods or return to the home page.',
};

export default function NotFound() {
  return (
    <main className="flex min-h-[100dvh] flex-col items-center justify-center gap-6 bg-void px-5 text-center text-text-primary">
      <Link href="/" className="bn-wordmark" aria-label="BioNexus home">
        <span className="bn-mark" aria-hidden="true">B<span className="bn-mark-dot" /></span>
        <span>BioNexus</span>
      </Link>
      <div>
        <p className="bn-kicker">404</p>
        <h1 className="mt-2 font-display text-3xl font-semibold">This page could not be found.</h1>
        <p className="mx-auto mt-3 max-w-[46ch] text-sm leading-6 text-text-secondary">
          The link may be old, or the page may have moved. The analysis methods and workspace are still here.
        </p>
      </div>
      <div className="flex flex-wrap items-center justify-center gap-3">
        <Link href="/analyze" className="bn-button bn-button-primary text-sm">Browse every workflow</Link>
        <Link href="/" className="bn-button text-sm">Back to home</Link>
      </div>
    </main>
  );
}
