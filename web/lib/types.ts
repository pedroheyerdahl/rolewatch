import type { components } from './api-types';

export const ROLE_LEVEL_LABELS = {
  entry: 'Entry-level',
  mid: 'Mid-level',
  senior: 'Senior',
  staff_principal: 'Staff / Principal',
} as const;

export type RoleLevel = keyof typeof ROLE_LEVEL_LABELS;

type Schemas = components['schemas'];
export type JobRow = Schemas['JobRow'];
export type WorkLocation = Schemas['WorkLocation'];
export type Evidence = Schemas['Evidence'];
export type Fact = Schemas['SavedFact'];
export type JobDetail = Schemas['JobDetail'];
export type Unknown = Schemas['Unknown'];
export type MatchingStatus = Schemas['MatchingStatus'];
export type WorkRole = Schemas['SavedWorkRole'];
export type Credential = Schemas['SavedCredential'];
export type Profile = Schemas['SavedProfile'];
export type CompanySettingsData = Schemas['CompanySettings'];
export type CoveredCompany = Schemas['CoveredCompany'];
export type ScreenOuts = Schemas['ScreenOuts'];
export type SearchPreferencesData = Schemas['SearchCriteria'];
export type LocationCatalog = Schemas['LocationCatalog'];
export type ParsedResume = Schemas['ParsedResume'];
export type JobBrowse = Schemas['JobBrowse'];
export type JobCounts = Schemas['JobCounts'];
export type JobMetadata = Schemas['JobMetadata'];
export type ScreeningFeedbackData = Schemas['ScreeningFeedback'];
export type JobFacetOption = Schemas['JobFacetOption'];
export type AdminOverview = Schemas['AdminOverview'];
export type CrawlHistory = Schemas['CrawlHistory'];
export type MatchHistory = Schemas['MatchHistory'];
export type ApplicationReport = Schemas['ApplicationReport'];
export type SkillReport = Schemas['SkillReport'];
export type SkillAnalysis = Schemas['SkillAnalysis'];
export type Invitation = Schemas['Invitation'];
export type ProductFeedbackPage = Schemas['ProductFeedbackPage'];
export type GuestMatch = Schemas['GuestMatch'];
export type JobFacetName = 'title' | 'place' | 'status';
