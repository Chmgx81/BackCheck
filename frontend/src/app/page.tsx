"use client";

import { Activity, ArchiveRestore, Database, ShieldCheck } from "lucide-react";
import styled from "styled-components";

const Page = styled.main`
  min-height: 100vh;
  padding: 48px clamp(20px, 5vw, 72px);
  color: #f3f4f6;
  background: #090b10;
`;

const Header = styled.header`
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 24px;
  margin-bottom: 72px;
`;

const Brand = styled.div`
  display: flex;
  align-items: center;
  gap: 12px;
  font-weight: 750;
  letter-spacing: 0.12em;
`;

const Status = styled.span`
  color: #a3e635;
  border: 1px solid #365314;
  background: #17220b;
  border-radius: 999px;
  padding: 7px 12px;
  font-size: 12px;
`;

const Hero = styled.section`
  max-width: 850px;
`;

const Eyebrow = styled.p`
  color: #a3e635;
  text-transform: uppercase;
  letter-spacing: 0.16em;
  font-size: 12px;
  font-weight: 700;
`;

const Heading = styled.h1`
  max-width: 780px;
  margin: 18px 0;
  font-size: clamp(42px, 8vw, 76px);
  line-height: 1.02;
  letter-spacing: -0.055em;
`;

const Subtitle = styled.p`
  max-width: 620px;
  color: #9ca3af;
  font-size: 18px;
  line-height: 1.7;
`;

const Grid = styled.section`
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
  gap: 16px;
  margin-top: 64px;
`;

const Tile = styled.article`
  border: 1px solid #252a35;
  background: #11151d;
  border-radius: 16px;
  padding: 22px;

  h2 { margin: 18px 0 8px; font-size: 16px; }
  p { color: #9ca3af; font-size: 13px; line-height: 1.6; }
`;

export default function Home() {
  return (
    <Page>
      <Header>
        <Brand><ShieldCheck size={23} /> BACKCHECK</Brand>
        <Status>RECOVERY VERIFICATION</Status>
      </Header>

      <Hero>
        <Eyebrow>Backup verification agent</Eyebrow>
        <Heading>Don't trust your backup status. Prove your recovery.</Heading>
        <Subtitle>
          BACKCHECK restores database backups inside isolated environments,
          verifies application-level data, and produces evidence-backed recovery receipts.
        </Subtitle>
      </Hero>

      <Grid>
        <Tile>
          <Database size={22} />
          <h2>Real restoration</h2>
          <p>Test the restored database, not just the backup file.</p>
        </Tile>
        <Tile>
          <ArchiveRestore size={22} />
          <h2>Isolated recovery</h2>
          <p>Run each test in a disposable Fly.io Sprite environment.</p>
        </Tile>
        <Tile>
          <Activity size={22} />
          <h2>Deterministic checks</h2>
          <p>Integrity, required records and application health checks decide the result.</p>
        </Tile>
      </Grid>
    </Page>
  );
}
