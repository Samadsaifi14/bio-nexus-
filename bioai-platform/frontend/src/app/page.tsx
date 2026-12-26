"use client";

import { useState } from "react";
import { ImmersiveStory } from "@/components/experience/ImmersiveStory";
import { WebGLCursor } from "@/components/experience/WebGLCursor";
import Link from "next/link";
import { AnimatePresence, motion, useReducedMotion } from "framer-motion";
import { ArrowRight, Atom, ChartScatter, Dna, MagnifyingGlass, ArrowUpRight, List, X } from "@phosphor-icons/react";
import { JsonLd } from "@/components/seo/JsonLd";
import { ORG_ID, SOFTWARE_ID, SITE_NAME, SITE_URL, WEBPAGE_ID, WEBSITE_ID } from "@/lib/seo";

const methods = [
  {
    number: "01", title: "NGS analysis", field: "Genomics", href: "/analyze/ngs-v2", icon: Dna,
    question: "What does this sequencing run actually support?",
    description: "Find published GEO count matrices, review sample groups and inspect R/DESeq2 results.",
    input: "GEO accession or raw gene counts", output: "Differential expression and R figures", boundary: "Statistical analysis requires raw counts and reviewed sample groups.",
  },
  {
    number: "02", title: "BLAST search", field: "Sequence biology", href: "/analyze/blast", icon: MagnifyingGlass,
    question: "Where does this sequence find its closest matches?",
    description: "Inspect hits with identity, coverage, scores, alignments and reference information.",
    input: "Protein or nucleotide sequence", output: "Ranked similarity hits", boundary: "Similarity alone does not establish function.",
  },
  {
    number: "03", title: "Molecular docking", field: "Structural biology", href: "/analyze/docking", icon: Atom,
    question: "How might this ligand fit the target?",
    description: "Review poses, affinity estimates and available interaction evidence alongside method details.",
    input: "Prepared target and ligand", output: "Pose and interaction views", boundary: "A docking score is a model estimate, not experimental binding.",
  },
  {
    number: "04", title: "Molecular dynamics", field: "Simulation", href: "/analyze/md-v2", icon: ChartScatter,
    question: "What changes during the simulated trajectory?",
    description: "Follow preparation, equilibration, production and trajectory quality checks for hosted implicit-solvent OpenMM.",
    input: "Prepared molecular system", output: "Trajectory and QC views", boundary: "The hosted workflow uses implicit solvent.",
  },
];

const reveal = { hidden: { opacity: 0, y: 24 }, visible: { opacity: 1, y: 0 } };

export default function LandingPage() {
  const [selected, setSelected] = useState(0);
  const [menuOpen, setMenuOpen] = useState(false);
  const reduceMotion = useReducedMotion();
  const method = methods[selected];
  const Icon = method.icon;
  const inView = reduceMotion ? undefined : { once: true, amount: 0.16 as const };

  return (
    <main className="bn-landing bn-immersive-landing min-h-[100svh] bg-void text-text-primary">
      <WebGLCursor />
      <a href="#main-content" className="sr-only focus:not-sr-only focus:fixed focus:left-4 focus:top-4 focus:z-[100] focus:bg-accent-cyan focus:px-4 focus:py-3 focus:text-surface-0">Skip to content</a>
      <header className="bn-site-header">
        <nav aria-label="Main navigation" className="mx-auto flex max-w-7xl items-center justify-between gap-4 px-[var(--page-gutter)] py-4">
          <Link href="/" className="bn-wordmark" aria-label="BioNexus home"><span className="bn-mark" aria-hidden="true">B<span className="bn-mark-dot" /></span><span>BioNexus</span></Link>
          <div className="flex items-center gap-3 sm:gap-8">
            <Link href="#methods" className="bn-nav-link hidden sm:inline-flex">Methods</Link>
            <Link href="#principles" className="bn-nav-link hidden md:inline-flex">How it works</Link>
            <Link href="/auth" className="bn-nav-link hidden md:inline-flex">Sign in</Link>
            <Link href="/analyze" className="bn-button bn-button-primary text-sm">Enter workspace <ArrowUpRight size={17} aria-hidden="true" /></Link>
            <button type="button" className="bn-nav-link sm:hidden" aria-expanded={menuOpen} aria-label={menuOpen ? "Close menu" : "Open menu"} onClick={() => setMenuOpen(open => !open)}>{menuOpen ? <X size={22} aria-hidden="true" /> : <List size={22} aria-hidden="true" />}</button>
          </div>
        </nav>
        {menuOpen && (
          <nav aria-label="Mobile navigation" className="mx-auto flex max-w-7xl flex-col gap-1 px-[var(--page-gutter)] pb-4 sm:hidden">
            <Link href="#methods" className="bn-nav-link py-2" onClick={() => setMenuOpen(false)}>Methods</Link>
            <Link href="#principles" className="bn-nav-link py-2" onClick={() => setMenuOpen(false)}>How it works</Link>
            <Link href="/auth" className="bn-nav-link py-2" onClick={() => setMenuOpen(false)}>Sign in</Link>
            <Link href="/privacy" className="bn-nav-link py-2" onClick={() => setMenuOpen(false)}>Privacy</Link>
            <Link href="/terms" className="bn-nav-link py-2" onClick={() => setMenuOpen(false)}>Terms</Link>
          </nav>
        )}
      </header>

      <div id="main-content">
        <ImmersiveStory />

        <section id="methods" className="bn-methods-section">
          <div className="mx-auto max-w-7xl px-[var(--page-gutter)] py-20 lg:py-28">
            <motion.div variants={reveal} initial={reduceMotion ? false : "hidden"} whileInView="visible" viewport={inView} transition={{ duration: .6 }} className="bn-section-heading">
              <div><p className="bn-kicker">Research methods</p><h2>Start with the question.</h2></div>
              <p>Choose a method to see the input, the evidence it can show, and the boundary that matters when interpreting it.</p>
            </motion.div>
            <div className="bn-method-explorer">
              <div className="bn-method-list" aria-label="Research methods">
                {methods.map((item, index) => {
                  const ItemIcon = item.icon;
                  return <button key={item.number} type="button" onClick={() => setSelected(index)} aria-pressed={selected === index} className={`bn-method-choice ${selected === index ? "is-selected" : ""}`}>
                    <span className="bn-method-number">{item.number}</span><span className="bn-method-icon"><ItemIcon size={23} aria-hidden="true" /></span><span className="bn-method-name"><strong>{item.title}</strong><small>{item.field}</small></span><ArrowUpRight size={18} className="bn-method-arrow" aria-hidden="true" />
                  </button>;
                })}
              </div>
              <div className="bn-method-detail" aria-live="polite">
                <AnimatePresence mode="wait" initial={false}>
                  <motion.div key={method.number} initial={reduceMotion ? false : { opacity: 0, y: 16 }} animate={{ opacity: 1, y: 0 }} exit={reduceMotion ? { opacity: 0 } : { opacity: 0, y: -12 }} transition={{ duration: .28, ease: "easeOut" }}>
                    <div className="bn-detail-top"><span>METHOD {method.number} / {method.field.toUpperCase()}</span><Icon size={27} aria-hidden="true" /></div>
                    <h3>{method.question}</h3><p className="bn-detail-description">{method.description}</p>
                    <dl className="bn-detail-facts"><div><dt>Begin with</dt><dd>{method.input}</dd></div><div><dt>Inspect</dt><dd>{method.output}</dd></div></dl>
                    <div className="bn-detail-boundary"><span>READ WITH CARE</span><p>{method.boundary}</p></div>
                    <Link href={method.href} className="bn-button bn-button-primary mt-8">Open {method.title} <ArrowRight size={18} aria-hidden="true" /></Link>
                  </motion.div>
                </AnimatePresence>
              </div>
            </div>
            <Link href="/analyze" className="bn-text-link mt-8 inline-flex">Browse every workflow <ArrowUpRight size={17} aria-hidden="true" /></Link>
          </div>
        </section>

        <section id="principles" className="bn-principles-section">
          <div className="mx-auto grid max-w-7xl gap-12 px-[var(--page-gutter)] py-20 lg:grid-cols-[.85fr_1.15fr] lg:gap-24 lg:py-28">
            <motion.div variants={reveal} initial={reduceMotion ? false : "hidden"} whileInView="visible" viewport={inView} transition={{ duration: .6 }}><p className="bn-kicker">The way we work</p><h2 className="bn-principles-title">Make room for the <em>why</em> behind a result.</h2><p className="mt-6 max-w-[42ch] leading-7 text-text-secondary">An output becomes useful when you can see where it came from and what it cannot tell you.</p></motion.div>
            <div className="bn-principles-list">
              {[
                ["01", "See the measurement", "Tables and figures show values returned by the run. Missing data is never treated as a measured zero."],
                ["02", "Keep the method in view", "Parameters, reference identity, quality checks and run status stay close to the result where available."],
                ["03", "Interpret with limits", "AI explanations are checked against recorded evidence. Grounding is not independent biological validation."],
              ].map(([number, title, copy]) => <motion.div key={number} variants={reveal} initial={reduceMotion ? false : "hidden"} whileInView="visible" viewport={inView} transition={{ duration: .5 }} className="bn-principle"><span>{number}</span><div><h3>{title}</h3><p>{copy}</p></div></motion.div>)}
            </div>
          </div>
        </section>
        <section className="bn-final-cta"><div className="mx-auto flex max-w-7xl flex-col justify-between gap-8 px-[var(--page-gutter)] py-16 md:flex-row md:items-end"><div><p className="bn-kicker">Your next question</p><h2>Take it into the workspace.</h2><p className="mt-3 text-sm text-text-secondary">Browse methods or start with a guided path.</p></div><Link href="/analyze" className="bn-button bn-button-primary self-start">Open workspace <ArrowUpRight size={18} aria-hidden="true" /></Link></div></section>
      </div>
      <footer className="bn-footer"><div className="mx-auto flex max-w-7xl flex-col justify-between gap-4 px-[var(--page-gutter)] py-8 sm:flex-row"><span>BioNexus · Built at Jamia Millia Islamia</span><div className="flex gap-6"><Link href="/privacy">Privacy</Link><Link href="/terms">Terms</Link><Link href="/auth">Sign in</Link><span>© {new Date().getFullYear()} BioNexus</span></div></div></footer>
      <JsonLd data={{ "@context": "https://schema.org", "@type": "WebPage", "@id": WEBPAGE_ID, url: `${SITE_URL}/`, name: "BioNexus: Bioinformatics research workspace", isPartOf: { "@id": WEBSITE_ID }, about: { "@id": SOFTWARE_ID }, mainEntity: { "@type": "SoftwareApplication", "@id": SOFTWARE_ID, name: SITE_NAME, applicationCategory: "ScienceApplication", applicationSubCategory: "Bioinformatics", operatingSystem: "Web", url: `${SITE_URL}/`, description: "Bioinformatics workspace for sequencing, sequence analysis and structural methods with result and provenance views.", featureList: ["NGS exploratory analysis and production planning", "BLAST similarity search", "Molecular docking", "Molecular dynamics", "Scientific result workspace"], creator: { "@id": ORG_ID } } }} />
    </main>
  );
}
