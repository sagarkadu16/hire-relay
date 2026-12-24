"""Cognito: who can sign in, what the app may ask for, and which groups exist."""

import aws_cdk as cdk
from aws_cdk import aws_cognito as cognito
from constructs import Construct

CALLBACK_URL = "http://localhost:8765/callback"
LOGOUT_URL = "http://localhost:8765/"
# Must equal MCP_SERVER_URL in .env. Cognito only binds a token to a server whose identifier is
# the exact URL the login asks for.
MCP_SERVER_URL = "http://localhost:9000/mcp"

GROUPS = {
    "recruiter": "May write, if the app also has the write scope",
    "viewer": "May only read",
    "company-acme": "Sees Acme data",
    "company-globex": "Sees Globex data",
}


class CognitoStack(cdk.Stack):
    def __init__(self, scope: Construct, construct_id: str, **kwargs) -> None:
        super().__init__(scope, construct_id, **kwargs)

        pool = cognito.UserPool(
            self,
            "UserPool",
            user_pool_name="recruiting-mcp",
            self_sign_up_enabled=False,
            sign_in_aliases=cognito.SignInAliases(username=True),
            password_policy=cognito.PasswordPolicy(
                min_length=12,
                require_lowercase=True,
                require_uppercase=True,
                require_digits=True,
                require_symbols=True,
            ),
            account_recovery=cognito.AccountRecovery.NONE,
            feature_plan=cognito.FeaturePlan.ESSENTIALS,  # includes managed login
            # Test users only, so "cdk destroy" should leave nothing behind.
            removal_policy=cdk.RemovalPolicy.DESTROY,
        )

        read = cognito.ResourceServerScope(scope_name="read", scope_description="Read data")
        write = cognito.ResourceServerScope(scope_name="write", scope_description="Request writes")
        resource_server = pool.add_resource_server(
            "ResourceServer",
            identifier=MCP_SERVER_URL,
            user_pool_resource_server_name="recruiting",
            scopes=[read, write],
        )

        client = pool.add_client(
            "AppClient",
            user_pool_client_name="recruiting-mcp-app",
            # A script on a laptop cannot keep a secret. PKCE protects the login instead.
            generate_secret=False,
            o_auth=cognito.OAuthSettings(
                flows=cognito.OAuthFlows(authorization_code_grant=True),
                scopes=[
                    cognito.OAuthScope.OPENID,
                    cognito.OAuthScope.resource_server(resource_server, read),
                    cognito.OAuthScope.resource_server(resource_server, write),
                ],
                callback_urls=[CALLBACK_URL],
                logout_urls=[LOGOUT_URL],
            ),
            supported_identity_providers=[cognito.UserPoolClientIdentityProvider.COGNITO],
            prevent_user_existence_errors=True,
            # Our server cannot see that a token was revoked, so tokens are short-lived.
            access_token_validity=cdk.Duration.hours(1),
            id_token_validity=cdk.Duration.hours(1),
            refresh_token_validity=cdk.Duration.days(1),
        )

        # Login domains must be unique across AWS, so add part of this stack's random ID.
        stack_uuid = cdk.Fn.select(2, cdk.Fn.split("/", self.stack_id))
        suffix = cdk.Fn.select(0, cdk.Fn.split("-", stack_uuid))
        domain = pool.add_domain(
            "Domain",
            cognito_domain=cognito.CognitoDomainOptions(domain_prefix=f"recruiting-mcp-{suffix}"),
            managed_login_version=cognito.ManagedLoginVersion.NEWER_MANAGED_LOGIN,
        )
        # Managed login pages do not work until the app client has a style.
        cognito.CfnManagedLoginBranding(
            self,
            "LoginStyle",
            user_pool_id=pool.user_pool_id,
            client_id=client.user_pool_client_id,
            use_cognito_provided_values=True,
        )

        for name, description in GROUPS.items():
            cognito.CfnUserPoolGroup(
                self,
                f"Group-{name}",
                user_pool_id=pool.user_pool_id,
                group_name=name,
                description=description,
            )

        # None of these are secret. They go into .env.
        cdk.CfnOutput(self, "CognitoUserPoolId", value=pool.user_pool_id)
        cdk.CfnOutput(self, "CognitoClientId", value=client.user_pool_client_id)
        cdk.CfnOutput(self, "CognitoDomain", value=domain.base_url())
