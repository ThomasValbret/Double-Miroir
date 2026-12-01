"""Collaboration ACL — policy enforces roles; models cannot self-grant."""

from __future__ import annotations

from datetime import datetime, timezone
from uuid import UUID

from double_miroir.domain.entities import (
    ROLE_RANK,
    ApprovalStatus,
    AuditEvent,
    CollaborationApproval,
    CollaborationRole,
    Comment,
    CommentTarget,
    Project,
    ProjectMembership,
    Review,
    ReviewStatus,
    Space,
    SpaceKind,
)
from double_miroir.domain.errors import IsolationError, NotFoundError, PolicyDeniedError


class CollaborationService:
    """In-memory collaboration layer (PG migration anchors tables)."""

    def __init__(self) -> None:
        self._spaces: dict[UUID, Space] = {}
        self._memberships: dict[UUID, ProjectMembership] = {}
        self._by_project: dict[UUID, list[UUID]] = {}
        self._comments: dict[UUID, Comment] = {}
        self._reviews: dict[UUID, Review] = {}
        self._approvals: dict[UUID, CollaborationApproval] = {}
        self._audit: list[AuditEvent] = []
        self._projects: dict[UUID, Project] = {}

    def _audit_log(
        self,
        *,
        actor: UUID | None,
        action: str,
        resource_type: str,
        resource_id: str,
        detail: dict | None = None,
    ) -> AuditEvent:
        event = AuditEvent(
            actor_profile_id=actor,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            detail=detail or {},
        )
        self._audit.append(event)
        return event

    def create_space(
        self,
        *,
        owner_profile_id: UUID,
        name: str,
        kind: SpaceKind = SpaceKind.PERSONAL,
    ) -> Space:
        space = Space(kind=kind, name=name, owner_profile_id=owner_profile_id)
        self._spaces[space.id] = space
        self._audit_log(
            actor=owner_profile_id,
            action="space.create",
            resource_type="space",
            resource_id=str(space.id),
            detail={"kind": kind.value, "name": name},
        )
        return space

    def get_space(self, space_id: UUID, *, actor: UUID) -> Space:
        space = self._spaces.get(space_id)
        if space is None:
            raise NotFoundError(f"Unknown space {space_id}")
        if space.kind == SpaceKind.PERSONAL and space.owner_profile_id != actor:
            # Team spaces rely on project membership for access.
            raise IsolationError("Personal space is not shared")
        return space

    def register_project(self, project: Project, *, space_id: UUID | None = None) -> Project:
        """Track a project and grant owner membership."""
        self._projects[project.id] = project
        membership = ProjectMembership(
            project_id=project.id,
            profile_id=project.owner_profile_id,
            role=CollaborationRole.OWNER,
            space_id=space_id,
        )
        self._memberships[membership.id] = membership
        self._by_project.setdefault(project.id, []).append(membership.id)
        self._audit_log(
            actor=project.owner_profile_id,
            action="project.register",
            resource_type="project",
            resource_id=str(project.id),
            detail={"space_id": str(space_id) if space_id else None},
        )
        return project

    def role_of(self, project_id: UUID, profile_id: UUID) -> CollaborationRole | None:
        for mid in self._by_project.get(project_id, []):
            m = self._memberships[mid]
            if m.profile_id == profile_id:
                return m.role
        return None

    def require_role(
        self,
        project_id: UUID,
        actor: UUID,
        *,
        minimum: CollaborationRole,
    ) -> CollaborationRole:
        role = self.role_of(project_id, actor)
        if role is None:
            raise IsolationError(f"Profile {actor} has no membership on project {project_id}")
        if ROLE_RANK[role] < ROLE_RANK[minimum]:
            raise PolicyDeniedError(
                f"Role {role.value} insufficient; need at least {minimum.value}"
            )
        return role

    def share_project(
        self,
        project_id: UUID,
        *,
        actor: UUID,
        profile_id: UUID,
        role: CollaborationRole,
        space_id: UUID | None = None,
    ) -> ProjectMembership:
        if role == CollaborationRole.OWNER:
            raise PolicyDeniedError("Cannot share as owner; transfer ownership separately")
        self.require_role(project_id, actor, minimum=CollaborationRole.ADMIN)
        existing = self.role_of(project_id, profile_id)
        if existing is not None:
            raise PolicyDeniedError(f"Profile already a member with role {existing.value}")
        membership = ProjectMembership(
            project_id=project_id,
            profile_id=profile_id,
            role=role,
            space_id=space_id,
            invited_by=actor,
        )
        self._memberships[membership.id] = membership
        self._by_project.setdefault(project_id, []).append(membership.id)
        self._audit_log(
            actor=actor,
            action="project.share",
            resource_type="project",
            resource_id=str(project_id),
            detail={"profile_id": str(profile_id), "role": role.value},
        )
        return membership

    def list_members(self, project_id: UUID, *, actor: UUID) -> list[ProjectMembership]:
        self.require_role(project_id, actor, minimum=CollaborationRole.VIEWER)
        return [self._memberships[mid] for mid in self._by_project.get(project_id, [])]

    def add_comment(
        self,
        project_id: UUID,
        *,
        actor: UUID,
        body: str,
        target_type: CommentTarget = CommentTarget.PROJECT,
        target_id: str | None = None,
    ) -> Comment:
        self.require_role(project_id, actor, minimum=CollaborationRole.REVIEWER)
        comment = Comment(
            project_id=project_id,
            author_profile_id=actor,
            target_type=target_type,
            target_id=target_id or str(project_id),
            body=body,
        )
        self._comments[comment.id] = comment
        self._audit_log(
            actor=actor,
            action="comment.create",
            resource_type="comment",
            resource_id=str(comment.id),
            detail={"project_id": str(project_id)},
        )
        return comment

    def open_review(
        self,
        project_id: UUID,
        *,
        actor: UUID,
        title: str,
        artifact_id: UUID | None = None,
        run_id: UUID | None = None,
        summary: str = "",
    ) -> Review:
        self.require_role(project_id, actor, minimum=CollaborationRole.EDITOR)
        review = Review(
            project_id=project_id,
            artifact_id=artifact_id,
            run_id=run_id,
            author_profile_id=actor,
            title=title,
            summary=summary,
        )
        self._reviews[review.id] = review
        self._audit_log(
            actor=actor,
            action="review.open",
            resource_type="review",
            resource_id=str(review.id),
            detail={"title": title},
        )
        return review

    def decide_review(
        self,
        review_id: UUID,
        *,
        actor: UUID,
        status: ReviewStatus,
    ) -> Review:
        review = self._reviews.get(review_id)
        if review is None:
            raise NotFoundError(f"Unknown review {review_id}")
        self.require_role(review.project_id, actor, minimum=CollaborationRole.REVIEWER)
        if status not in {
            ReviewStatus.APPROVED,
            ReviewStatus.CHANGES_REQUESTED,
            ReviewStatus.CLOSED,
        }:
            raise PolicyDeniedError(f"Invalid review decision {status}")
        review = review.model_copy(
            update={
                "status": status,
                "decided_at": datetime.now(timezone.utc),
                "decided_by": actor,
            }
        )
        self._reviews[review_id] = review
        self._audit_log(
            actor=actor,
            action="review.decide",
            resource_type="review",
            resource_id=str(review_id),
            detail={"status": status.value},
        )
        return review

    def request_approval(
        self,
        project_id: UUID,
        *,
        actor: UUID,
        action_summary: str,
        review_id: UUID | None = None,
    ) -> CollaborationApproval:
        self.require_role(project_id, actor, minimum=CollaborationRole.EDITOR)
        approval = CollaborationApproval(
            project_id=project_id,
            review_id=review_id,
            requester_profile_id=actor,
            action_summary=action_summary,
        )
        self._approvals[approval.id] = approval
        self._audit_log(
            actor=actor,
            action="approval.request",
            resource_type="approval",
            resource_id=str(approval.id),
            detail={"summary": action_summary},
        )
        return approval

    def decide_approval(
        self,
        approval_id: UUID,
        *,
        actor: UUID,
        approve: bool,
    ) -> CollaborationApproval:
        approval = self._approvals.get(approval_id)
        if approval is None:
            raise NotFoundError(f"Unknown approval {approval_id}")
        self.require_role(approval.project_id, actor, minimum=CollaborationRole.ADMIN)
        if approval.requester_profile_id == actor:
            raise PolicyDeniedError("Requester cannot self-approve")
        status = ApprovalStatus.APPROVED if approve else ApprovalStatus.REJECTED
        approval = approval.model_copy(
            update={
                "status": status,
                "approver_profile_id": actor,
                "decided_at": datetime.now(timezone.utc),
            }
        )
        self._approvals[approval_id] = approval
        self._audit_log(
            actor=actor,
            action="approval.decide",
            resource_type="approval",
            resource_id=str(approval_id),
            detail={"status": status.value},
        )
        return approval

    def audit_trail(
        self,
        *,
        resource_type: str | None = None,
        resource_id: str | None = None,
    ) -> list[AuditEvent]:
        events = self._audit
        if resource_type:
            events = [e for e in events if e.resource_type == resource_type]
        if resource_id:
            events = [e for e in events if e.resource_id == resource_id]
        return list(events)
