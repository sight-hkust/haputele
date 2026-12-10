// Kratos's mapper for institutional SSO providers (plan §9), in dev and, as
// the playbook ships it, in production. Registration is disabled, so this
// runs only if Kratos ever tries to register an SSO login, which it doesn't:
// an unlinked SSO login is refused with message 4000001 (§9.3). Linking from
// settings leaves the identity's traits as they are (SSO-1a).
local claims = std.extVar('claims');
{
  identity: {
    traits: {
      email: claims.email,
    },
  },
}
