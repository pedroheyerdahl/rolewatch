import { notFound } from 'next/navigation';
import type { ReactNode } from 'react';
import { workspaceSession } from '../session';

/** Every admin tab is for admins only; anyone else gets a plain 404. */
export default async function AdminLayout({ children }: { children: ReactNode }) {
  if (!(await workspaceSession()).canAdmin) notFound();

  return children;
}
