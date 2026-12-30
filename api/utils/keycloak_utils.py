from typing import Any, Dict, List, Optional

import structlog
from django.conf import settings
from django.db import transaction
from keycloak import KeycloakOpenID
from keycloak.exceptions import KeycloakError

from api.models import Organization
from authorization.models import OrganizationMembership, User

logger = structlog.getLogger(__name__)


class KeycloakManager:
    """
    Utility class to manage Keycloak integration with Django.
    Handles token validation, user synchronization, and role mapping.
    """

    def __init__(self) -> None:
        self.server_url = settings.KEYCLOAK_SERVER_URL
        self.realm = settings.KEYCLOAK_REALM
        self.client_id = settings.KEYCLOAK_CLIENT_ID
        self.client_secret = settings.KEYCLOAK_CLIENT_SECRET

        self.keycloak_openid = KeycloakOpenID(
            server_url=self.server_url,
            client_id=self.client_id,
            realm_name=self.realm,
            client_secret_key=self.client_secret,
        )

    def get_keycloak_client(self) -> KeycloakOpenID:
        """
        Get a Keycloak client instance.
        """
        return self.keycloak_openid

    def get_token(self, username: str, password: str) -> Dict[str, Any]:
        """
        Get a Keycloak token for a user.

        Args:
            username: The username
            password: The password

        Returns:
            Dict containing the token information
        """
        try:
            return self.keycloak_openid.token(username, password)
        except KeycloakError as e:
            logger.error(f"Error getting token: {e}")
            raise

    def validate_token(
        self, token: str, token_info: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        """
        Validate a token (Django JWT or Keycloak) and return the user info.

        Args:
            token: The token to validate
            token_info: An introspection response for this token, if the caller
                already has one. Passing it avoids a second introspect call to
                Keycloak - callers that need the introspection data themselves
                (for roles and organizations) would otherwise cause two
                identical network round-trips per request.

        Returns:
            Dict containing the user information
        """
        from rest_framework_simplejwt.exceptions import InvalidToken, TokenError
        from rest_framework_simplejwt.tokens import AccessToken

        # First, try to validate as Django JWT token
        try:
            logger.debug("Attempting to validate as Django JWT token")
            access_token = AccessToken(token)  # type: ignore[arg-type]
            user_id = access_token.get("user_id")

            if user_id:
                logger.debug(f"Valid Django JWT token for user_id: {user_id}")
                try:
                    from authorization.models import User

                    user = User.objects.get(id=user_id)
                    # Deliberately no user.save() here. It rewrote every
                    # column of an unchanged row on every authenticated
                    # request, taking a row lock for no benefit - and since
                    # concurrent requests for one user contend on that single
                    # row, it serialized them against each other.

                    # NOTE: Organizations are managed in DataSpace database, not Keycloak
                    # Organization memberships should be created/managed through DataSpace's
                    # organization management interface, not during Keycloak sync

                    # Log for debugging Keycloak validation")
                    # Return user info in Keycloak format
                    return {
                        "sub": (
                            str(user.keycloak_id)
                            if hasattr(user, "keycloak_id") and user.keycloak_id
                            else str(user.id)
                        ),
                        "preferred_username": user.username,
                        "email": user.email,
                        "given_name": user.first_name,
                        "family_name": user.last_name,
                    }
                except User.DoesNotExist:
                    logger.warning(f"User with id {user_id} not found in database")
        except (TokenError, InvalidToken) as e:
            logger.debug(f"Not a valid Django JWT token: {e}, trying Keycloak validation")
        except Exception as e:
            logger.debug(f"Error validating Django JWT: {e}, trying Keycloak validation")

        # If Django JWT validation failed, try Keycloak token validation
        try:
            # Verify the token is valid. Reuses the caller's introspection when
            # one was supplied, rather than repeating the round-trip.
            if token_info is None:
                token_info = self.keycloak_openid.introspect(token)
            if not token_info.get("active", False):
                logger.warning("Token is not active")
                return {}

            # Introspection often already carries everything needed. Calling
            # userinfo anyway costs a round-trip that, on deployments where the
            # client lacks the scope for it, is guaranteed to fail with 403 and
            # fall through to exactly the same data - measured as roughly a
            # third of this request's latency on dev.
            if token_info.get("sub") and (
                token_info.get("email") or token_info.get("preferred_username")
            ):
                user_info = {
                    "sub": token_info.get("sub"),
                    "preferred_username": token_info.get("username")
                    or token_info.get("preferred_username"),
                    "email": token_info.get("email"),
                    "email_verified": token_info.get("email_verified", False),
                    "name": token_info.get("name"),
                    "given_name": token_info.get("given_name"),
                    "family_name": token_info.get("family_name"),
                }
                return {k: v for k, v in user_info.items() if v is not None}

            # Otherwise ask userinfo, falling back to introspection data if it
            # is not available to this client.
            try:
                user_info = self.keycloak_openid.userinfo(token)
                if isinstance(user_info, bytes):
                    import json

                    user_info = json.loads(user_info.decode("utf-8"))
                return user_info  # type: ignore[return-value]
            except KeycloakError as userinfo_error:
                # If userinfo fails (e.g., 403), extract user info from token introspection
                logger.warning(
                    f"Userinfo endpoint failed ({userinfo_error}), using token introspection data"
                )

                # Build user info from introspection response
                user_info = {
                    "sub": token_info.get("sub"),
                    "preferred_username": token_info.get("username")
                    or token_info.get("preferred_username"),
                    "email": token_info.get("email"),
                    "email_verified": token_info.get("email_verified", False),
                    "name": token_info.get("name"),
                    "given_name": token_info.get("given_name"),
                    "family_name": token_info.get("family_name"),
                }

                # Remove None values
                user_info = {k: v for k, v in user_info.items() if v is not None}
                return user_info

        except KeycloakError as e:
            logger.error(f"Error validating token: {e}")
            return {}

    def get_user_roles_from_token_info(self, token_info: dict) -> list[str]:
        """
        Extract roles from token introspection data.

        Args:
            token_info: Token introspection response

        Returns:
            List of role names
        """
        roles: list[str] = []

        # Extract realm roles
        realm_access = token_info.get("realm_access", {})
        if realm_access and "roles" in realm_access:
            roles.extend(realm_access["roles"])  # type: ignore[no-any-return]

        # Extract client roles
        resource_access = token_info.get("resource_access", {})
        client_id = settings.KEYCLOAK_CLIENT_ID
        if resource_access and client_id in resource_access:
            client_roles = resource_access[client_id].get("roles", [])
            roles.extend(client_roles)

        return roles

    def get_user_organizations_from_token_info(self, token_info: dict) -> List[Dict[str, Any]]:
        """
        Get organizations from token introspection data.

        NOTE: In DataSpace, organizations are ALWAYS managed in the database.
        This method always returns an empty list.

        Args:
            token_info: Token introspection response (not used)

        Returns:
            Empty list - organizations are managed in DataSpace database
        """
        # Organizations are managed in DataSpace database, not Keycloak
        logger.debug("Organizations are managed in DataSpace DB, returning empty list")
        return []

    def get_user_roles(self, token: str) -> list[str]:
        """
        Extract roles from a Keycloak token.

        Args:
            token: The user's token

        Returns:
            List of role names
        """
        try:
            # Decode the token to get user info
            token_info = self.keycloak_openid.decode_token(token)

            roles: list[str] = []

            # Extract realm roles
            realm_access = token_info.get("realm_access", {})
            if realm_access and "roles" in realm_access:
                roles.extend(realm_access["roles"])  # type: ignore[no-any-return]

            # Extract client roles
            resource_access = token_info.get("resource_access", {})
            client_id = settings.KEYCLOAK_CLIENT_ID
            if resource_access and client_id in resource_access:
                client_roles = resource_access[client_id].get("roles", [])
                roles.extend(client_roles)

            return roles
        except Exception as e:
            logger.error(f"Error getting user roles: {e}")
            return []

    def get_user_organizations(self, token: str) -> List[Dict[str, Any]]:
        """
        Get the organizations a user belongs to from their token.

        NOTE: In DataSpace, organizations and memberships are ALWAYS managed
        in the database, NOT in Keycloak. This method always returns an empty list.

        Organizations should be retrieved using AuthorizationService.get_user_organizations()
        which queries the OrganizationMembership table.

        Args:
            token: The user's token (not used)

        Returns:
            Empty list - organizations are managed in DataSpace database
        """
        # Organizations are managed in DataSpace database, not Keycloak
        # Always return empty list - the actual organizations will be fetched
        # from the database via AuthorizationService.get_user_organizations()
        logger.debug("Organizations are managed in DataSpace DB, returning empty list")
        return []

    def update_user_in_keycloak(self, user: User) -> bool:
        """Update user details in Keycloak using admin credentials."""
        if not user.keycloak_id:
            logger.warning("Cannot update user in Keycloak: No keycloak_id", user_id=str(user.id))
            return False

        try:
            # Get admin credentials from settings
            admin_username = getattr(settings, "KEYCLOAK_ADMIN_USERNAME", "")
            admin_password = getattr(settings, "KEYCLOAK_ADMIN_PASSWORD", "")
            # Log credential presence (not the actual values)
            logger.info(
                "Admin credentials check",
                username_present=bool(admin_username),
                password_present=bool(admin_password),
            )

            if not admin_username or not admin_password:
                logger.error("Keycloak admin credentials not configured")
                return False

            from keycloak import KeycloakOpenID

            # First get an admin token directly
            keycloak_openid = KeycloakOpenID(
                server_url=self.server_url,
                client_id="admin-cli",  # Special client for admin operations
                realm_name="master",  # Admin users are in master realm
                verify=True,
            )

            # Get token
            try:
                token = keycloak_openid.token(
                    username=admin_username,
                    password=admin_password,
                    grant_type="password",
                )
                access_token = token.get("access_token")

                if not access_token:
                    logger.error("Failed to get admin access token")
                    return False

                # Now use the token to update the user
                import requests

                headers = {
                    "Authorization": f"Bearer {access_token}",
                    "Content-Type": "application/json",
                }

                user_data = {
                    "firstName": user.first_name,
                    "lastName": user.last_name,
                    "email": user.email,
                    "emailVerified": True,
                }

                # Direct API call to update user
                base_url = self.server_url.rstrip("/")  # Remove any trailing slash
                response = requests.put(
                    f"{base_url}/admin/realms/{self.realm}/users/{user.keycloak_id}",
                    headers=headers,
                    json=user_data,
                )

                if response.status_code == 204:  # Success for this endpoint
                    logger.info(
                        "Successfully updated user in Keycloak",
                        user_id=str(user.id),
                        keycloak_id=user.keycloak_id,
                    )
                    return True
                else:
                    logger.error(
                        f"Failed to update user in Keycloak: {response.status_code}: {response.text}",
                        user_id=str(user.id),
                    )
                    return False

            except Exception as token_error:
                logger.error(
                    f"Error getting admin token: {str(token_error)}",
                    user_id=str(user.id),
                )
                return False

        except Exception as e:
            logger.error(f"Error updating user in Keycloak: {str(e)}", user_id=str(user.id))
            return False

    @transaction.atomic
    def sync_user_from_keycloak(
        self,
        user_info: Dict[str, Any],
        roles: List[str],
        organizations: Optional[List[Dict[str, Any]]] = None,
    ) -> Optional[User]:
        """
        Synchronize user information from Keycloak to Django.
        Creates or updates the User record.

        NOTE: Organizations are ALWAYS managed in DataSpace database, not Keycloak.
        Organization memberships should be created/managed through DataSpace's
        organization management interface. This method does NOT sync organizations.

        Args:
            user_info: User information from Keycloak
            roles: User roles from Keycloak (for is_staff/is_superuser only)
            organizations: Ignored - organizations are managed in DataSpace database

        Returns:
            The synchronized User object or None if failed
        """
        try:
            keycloak_id = user_info.get("sub")
            email = user_info.get("email")
            username = user_info.get("preferred_username") or email

            if not keycloak_id or not username:
                logger.error("Missing required user information from Keycloak")
                return None

            # First, try to find user by keycloak_id
            user = User.objects.filter(keycloak_id=keycloak_id).first()

            if not user and email:
                # If not found by keycloak_id, check if user exists with same email
                # and update their keycloak_id (handles pre-existing users)
                user = User.objects.filter(email=email).first()
                if user:
                    logger.info(
                        f"Found existing user with email {email}, updating keycloak_id to {keycloak_id}"
                    )

            if user:
                # Update existing user, but only write when something actually
                # changed. The unconditional save this replaces was the cause
                # of the connection exhaustion: every login rewrote the same
                # row, so concurrent logins for one user queued on a row lock
                # (pg_stat_activity showed "Lock: tuple" and
                # "Lock: transactionid" on UPDATE "ds_user"), each holding a
                # database connection while it waited.
                desired = {
                    "keycloak_id": keycloak_id,
                    "username": username,
                    "email": email,
                    # Names come from Keycloak only while ours are empty. A token
                    # keeps the name it was issued with, so copying it on every
                    # request undid profile edits made since (#343).
                    "first_name": user.first_name or user_info.get("given_name", ""),
                    "last_name": user.last_name or user_info.get("family_name", ""),
                    "is_active": True,
                    "is_staff": "admin" in roles,
                    "is_superuser": "admin" in roles,
                }
                changed = [
                    field
                    for field, value in desired.items()
                    if getattr(user, field) != value
                ]
                if changed:
                    for field in changed:
                        setattr(user, field, desired[field])
                    # update_fields keeps the UPDATE narrow instead of
                    # rewriting every column.
                    user.save(update_fields=changed)

                # Try to merge external contributor if email was just updated or verified
                try:
                    email_verified = user_info.get("email_verified", False)
                    if email_verified and "email" in changed:
                        from api.services.external_contributor_service import (
                            merge_external_contributor_into_user,
                        )

                        merge_external_contributor_into_user(user)
                except Exception as merge_error:
                    logger.error(f"Error merging contributor into user: {merge_error}")

                return user
            else:
                # Create new user
                user = User(
                    keycloak_id=keycloak_id,
                    username=username,
                    email=email,
                    first_name=user_info.get("given_name", ""),
                    last_name=user_info.get("family_name", ""),
                    is_active=True,
                )

            # Update user roles based on Keycloak roles
            if "admin" in roles:
                user.is_staff = True
                user.is_superuser = True
            else:
                user.is_staff = False
                user.is_superuser = False

            user.save()

            # Try to merge external contributor into user if email is verified
            try:
                email_verified = user_info.get("email_verified", False)
                if email_verified and user.email:
                    from api.services.external_contributor_service import (
                        merge_external_contributor_into_user,
                    )

                    merge_external_contributor_into_user(user)
            except Exception as merge_error:
                logger.error(f"Error merging contributor into user: {merge_error}")
                # Never break login due to merge failure

            return user
        except Exception as e:
            logger.error(f"Error synchronizing user from Keycloak: {e}")
            if hasattr(e, "errors"):
                logger.error(f"Elasticsearch bulk errors: {e.errors}")
            return None


# Create a singleton instance
keycloak_manager = KeycloakManager()
