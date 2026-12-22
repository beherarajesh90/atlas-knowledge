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
  id: string;
  title: string;
  owner_id: string;
  owner_email: string;
  status: string;
  created_at: string;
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
