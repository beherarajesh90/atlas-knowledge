import type { ScopeLabels } from "../lib/scope";

export type Role = "admin" | "knowledge_manager" | "employee" | "auditor";

export interface Membership {
  tenant_id: string;
  name: string;
  role: Role;
}
export interface Me {
  user_id: string;
  email: string;
  memberships: Membership[];
}
export interface Doc {
  source_type: string;
  id: string;
  title: string;
  owner_id: string;
  owner_email: string;
  status: string;
  created_at: string;
  filename: string | null;
  /** State of the newest upload: none, pending, ready or failed. */
  ingest_status: "none" | "pending" | "ready" | "failed";
  searchable: boolean;
  /** The caller owns the document or holds a manage grant. */
  can_manage: boolean;
  review_by: string | null;
  review_overdue: boolean;
  /** Only for people who can read the newer document. */
  replaced_by: { id: string; title: string } | null;
  /** An admin has put a legal hold on it. */
  held: boolean;
  /** Counts by type, for people who manage it. Null for everyone else, or not yet read. */
  personal_data: Record<string, number> | null;
}
export interface Deletions {
  waiting: { id: string; title: string; deleted_at: string | null; purge_from: string | null; held: boolean; own_hold: boolean }[];
  more_waiting: boolean;
  records: { document_id: string; deleted_at: string | null; tried_at: string; checked: boolean; problem: string | null; attempts: number }[];
}
export interface Version {
  id: string;
  version_number: number;
  filename: string;
  size_bytes: number;
  status: string;
  is_current: boolean;
  created_at: string;
  job_status: string | null;
  error_code: string | null;
  error_message: string | null;
  source_url: string | null;
  fetched_at: string | null;
  notes: string[];
  /** Read by an older parser than the one running now. */
  parser_outdated: boolean;
  /** The vision model that described pictures in this version, if any. */
  description_model: string | null;
}
export interface ExtractedPassage {
  chunk_id: string;
  ordinal: number;
  section: string | null;
  page: number | null;
  text: string;
  /** "ocr" when the text was recognised from an image and may contain mistakes. */
  extraction: string | null;
}
export interface ExtractedText {
  version_id: string;
  version_number: number;
  filename: string;
  mime_type: string;
  /** What `page` means: page, slide, sheet, table, email, file or section. */
  locator: string;
  total: number;
  /** Sentences about pages that could not be read. */
  notes: string[];
  passages: ExtractedPassage[];
}
export interface RefreshResult {
  changed: boolean;
  version_number: number;
  is_current: boolean;
  /** pending, ready or failed */
  version_status: string;
}
export interface Job {
  id: string;
  document_id: string;
  document_title: string;
  filename: string;
  version_number: number;
  status: "queued" | "running" | "succeeded" | "failed";
  attempt_count: number;
  error_code: string | null;
  error_message: string | null;
  created_at: string;
  finished_at: string | null;
}
export interface Hit {
  chunk_id: string;
  document_id: string;
  document_title: string;
  section: string | null;
  page: number | null;
  text: string;
  score: number;
  extraction: string | null;
  /** What `page` means for this file. */
  locator: string;
  review_overdue: boolean;
}
export interface CertifiedAnswer {
  id: string;
  questions: string[];
  content: string;
  by: string | null;
  at: string;
  review_by: string;
  needs_review: ("changed" | "replaced" | "overdue" | "duplicate")[];
  sources: { n: number; document_id: string; title: string; cited: boolean }[];
}
export interface Collection {
  id: string;
  name: string;
  /** How many of its documents this person can read. */
  documents: number;
}
export interface Page<T> {
  items: T[];
  next_cursor: string | null;
}
export type PrincipalType = "user" | "group" | "workspace";
export type Permission = "read" | "manage";
export interface Grant {
  principal_type: PrincipalType;
  principal_id: string;
  permission: Permission;
}
export interface Reader {
  user_id: string;
  email: string;
  display_name: string;
  via: string[];
}
export interface Member {
  user_id: string;
  email: string;
  display_name: string;
  role: Role;
  status: string;
  kind: "person" | "service";
}
export interface ServiceAccount {
  user_id: string;
  name: string;
  email: string;
}
export interface Invite {
  id: string;
  email: string;
  role: Role;
  status: string;
}
export interface Group {
  id: string;
  name: string;
  member_count: number;
  external_name: string | null;
}
export interface GroupMember {
  user_id: string;
  email: string;
  display_name: string;
}
export interface Person {
  user_id: string;
  email: string;
  display_name: string;
  role: Role;
  kind: "person" | "service";
}
export interface Directory {
  people: Person[];
  groups: { id: string; name: string }[];
}
export interface AuditEvent {
  id: string;
  actor_id: string | null;
  actor_email: string | null;
  action: string;
  resource_type: string;
  resource_id: string | null;
  outcome: string;
  correlation_id: string | null;
  detail: Record<string, unknown>;
  created_at: string;
}

export interface AnswerSource {
  n: number;
  document_id: string;
  chunk_id: string;
  title: string;
  section: string | null;
  page: number | null;
  text: string | null;
  similarity: number | null;
  cited: boolean;
  /** What `page` means for this file. */
  locator?: string;
  review_overdue?: boolean;
}
export type MessageStatus = "complete" | "abstained" | "ungrounded" | "failed" | "cancelled";
export type AnswerMode = "normal" | "research";
/** One step research mode took. `n` is the source it was about, once the answer is saved. */
export interface ResearchStep {
  tool: string;
  detail: string;
  found: number | null;
  n: number | null;
}
export interface ChatMessage {
  id: string;
  role: "user" | "assistant";
  content: string;
  status: MessageStatus;
  created_at: string;
  withheld: boolean;
  sources: AnswerSource[];
  feedback: 1 | -1 | null;
  mode: AnswerMode;
  trace: ResearchStep[];
  /** On a question that was limited: what to, with the names visible now. */
  scope?: ScopeLabels | null;
  /** On an answer that was certified when it was given. */
  certified?: { current: boolean; by: string | null; at: string | null } | null;
}
export interface ConversationSummary {
  id: string;
  title: string;
  created_at: string;
  updated_at: string;
}
export interface ConversationDetail extends ConversationSummary {
  messages: ChatMessage[];
}
export interface ConversationPage {
  items: ConversationSummary[];
  next_cursor: string | null;
}
export interface Neighbour {
  ordinal: number;
  page: number | null;
  text: string;
}
export interface Passage {
  version_id: string;
  ordinal: number;
  mime_type: string;
  /** What `page` means for this file. */
  locator: string;
  /** Passages beside this one that the model may also have been given. */
  neighbours: Neighbour[];
  chunk_id: string;
  document_id: string;
  document_title: string;
  filename: string | null;
  section: string | null;
  page: number | null;
  text: string;
  extraction: string | null;
}

export interface UsageTotals {
  questions: number;
  answered: number;
  abstained: number;
  failed: number;
  cancelled: number;
  prompt_tokens: number;
  completion_tokens: number;
  cost_usd: number;
  unpriced: number;
  estimated: number;
}
export interface Usage {
  days: number;
  totals: UsageTotals;
  by_day: { day: string; questions: number; cost_usd: number }[];
  by_model: { model: string; questions: number; cost_usd: number; median_latency_ms: number | null }[];
  by_user: { email: string; questions: number; cost_usd: number }[];
  by_kind: { kind: string; questions: number; prompt_tokens: number; completion_tokens: number; cost_usd: number }[];
}
export interface WorkspaceSettings {
  answers_per_user_hour: number;
  answers_per_tenant_day: number;
  answer_model: string | null;
  default_model: string;
  available_models: string[];
  provider: string;
  provider_host: string;
  key_configured: boolean;
  describe_images: boolean;
  /** On before, but the server's vision model or address changed, so it needs confirming again. */
  describe_images_needs_confirmation: boolean;
  describe_images_per_day: number;
  /** null: no vision model is set up on the server, so descriptions cannot be turned on. */
  vision_model: string | null;
  vision_where: "local" | "hosted" | null;
  vision_host: string | null;
  /** The server's switch for research mode, and this workspace's. */
  research_available: boolean;
  research_enabled: boolean;
  research_max_calls: number;
  research_max_seconds: number;
  research_max_tokens: number;
  research_ceiling_calls: number;
  research_ceiling_seconds: number;
  research_ceiling_tokens: number;
  collect_gaps: boolean;
  allow_api_keys: boolean;
  retry_refusals: boolean;
  purge_after_days: number;
  retention_days: number;
  held: boolean;
  max_documents: number;
  max_storage_mb: number;
  documents_used: number;
  storage_used_mb: number;
  /** null: the server has no second model, so the switch does nothing. */
  strong_model: string | null;
}
export interface ApiKey {
  id: string;
  name: string;
  ending: string;
  created_at: string;
  expires_at: string;
  revoked: boolean;
  expired: boolean;
  last_used_on: string | null;
  owner: string | null;
}
export interface ApiKeys {
  allowed: boolean;
  keys: ApiKey[];
}
export type NewApiKey = ApiKey & { key: string };
export interface GapGroup {
  question: string;
  items: { id: string; question: string; day: string }[];
}
export interface Report {
  id: string;
  day: string;
  question: string;
  status: string;
  /** Null when it rests on documents the curator can't read. */
  answer: string | null;
  sources: { n: number; document_id: string; title: string; cited: boolean; passage: string | null }[];
}
export interface TestCase {
  id: string;
  question: string;
  expected: string | null;
  should_abstain: boolean;
  documents: { id: string; title: string }[];
  linked: boolean;
  created_at: string;
}
export type FeedbackReason = "wrong" | "incomplete" | "wrong_source" | "unclear" | "other";
export interface FeedbackItem {
  message_id: string;
  rating: 1 | -1;
  reason: FeedbackReason | null;
  comment: string | null;
  model: string | null;
  prompt_version: string | null;
  created_at: string;
}
export interface FeedbackPage {
  summary: { up: number; down: number; by_reason: Record<string, number>; by_model: Record<string, { up: number; down: number }> };
  items: FeedbackItem[];
  next_cursor: string | null;
}
export interface EvalBlock {
  cases: number;
  pass_rate?: number;
  false_abstention_rate?: number;
  false_answer_rate?: number;
  citation_hit_rate?: number;
  ungrounded_answers?: number;
  leaks?: number;
  latency_ms_median?: number | null;
  latency_ms_p95?: number | null;
  completion_tokens?: number;
}
export interface EvalRun {
  id: string;
  created_at: string;
  dataset: string;
  dataset_hash: string | null;
  label: string;
  model: string | null;
  prompt_version: string | null;
  answer_min_similarity: number | null;
  git_commit: string | null;
  summary: { all: EvalBlock; report: EvalBlock; calibration: EvalBlock; ran_at?: string | null; duration_s?: number | null };
}
export interface EvalCase {
  id: string;
  kind: string;
  split: string;
  status: string;
  text: string;
  cited: string[];
  latency_ms: number | null;
  passed: boolean;
  leak: boolean;
}
export interface EvalRunDetail extends EvalRun {
  cases: EvalCase[];
}
/** The rows of a spreadsheet around one passage. */
export interface SheetRows {
  sheet: string;
  columns: string[];
  rows: { number: number; cells: string[]; cited: boolean }[];
  more_before: boolean;
  more_after: boolean;
}
export interface Source {
  id: string;
  name: string;
  kind: string;
  status: "new" | "ok" | "paused" | "error" | "off";
  message: string | null;
  last_run_at: string | null;
  documents: number;
  pending_removals: number;
  pending_digest: string | null;
  problems: { item: string; problem: string }[];
}
export interface Sources {
  workspace_id: string;
  sources: Source[];
}
