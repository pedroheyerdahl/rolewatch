import './styles.css';
import type { Metadata } from 'next';
export const metadata: Metadata = { title: 'Rolewatch', description: 'A focused inbox for your next role.' };
export default function Layout({ children }: Readonly<{children:React.ReactNode}>) { return <html lang="en"><body>{children}</body></html>; }
