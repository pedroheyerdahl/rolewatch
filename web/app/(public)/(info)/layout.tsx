import type { ReactNode } from 'react';
import { PublicInfo } from '../public-info';

export default function PublicInfoLayout({ children }: { children: ReactNode }) {
  return <PublicInfo>{children}</PublicInfo>;
}
