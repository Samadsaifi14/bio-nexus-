import { ImageResponse } from 'next/og';

// Social preview card (1200x630) in the sea-glass identity. Generated at
// build/request time by Next's file convention, so og:image and
// twitter:image always exist and always match the live brand tokens.
export const alt =
  'Bio Nexus — Bioinformatics analysis with traceable scientific evidence';
export const size = { width: 1200, height: 630 };
export const contentType = 'image/png';

export default function OpengraphImage() {
  return new ImageResponse(
    (
      <div
        style={{
          width: '100%',
          height: '100%',
          display: 'flex',
          flexDirection: 'column',
          justifyContent: 'space-between',
          background: '#f7f8f5',
          color: '#203c38',
          padding: '72px 80px',
          fontFamily: 'Georgia, serif',
        }}
      >
        <div style={{ display: 'flex', alignItems: 'center', gap: 24 }}>
          <div
            style={{
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'center',
              width: 84,
              height: 84,
              border: '3px solid #2c6f65',
              borderRadius: '24px 8px 24px 8px',
              background: '#f1f6f2',
              color: '#2c6f65',
              fontSize: 52,
              fontWeight: 600,
            }}
          >
            B
          </div>
          <div style={{ display: 'flex', fontSize: 44, fontWeight: 600 }}>
            Bio Nexus
          </div>
        </div>
        <div style={{ display: 'flex', flexDirection: 'column', gap: 28 }}>
          <div
            style={{
              display: 'flex',
              fontSize: 68,
              lineHeight: 1.12,
              maxWidth: 980,
            }}
          >
            Bioinformatics analysis with traceable scientific evidence
          </div>
          <div
            style={{
              display: 'flex',
              fontSize: 30,
              color: '#4c6761',
              fontFamily: 'Arial, sans-serif',
            }}
          >
            26 analysis methods · sequence · structure · docking · NGS/RNA-seq
          </div>
        </div>
        <div
          style={{
            display: 'flex',
            borderTop: '2px solid #d6e1d9',
            paddingTop: 28,
            fontSize: 26,
            color: '#2c6f65',
            fontFamily: 'Arial, sans-serif',
            fontWeight: 700,
            letterSpacing: 2,
          }}
        >
          BIO-NEXUS-EBON.VERCEL.APP
        </div>
      </div>
    ),
    { ...size },
  );
}
