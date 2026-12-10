// Registration is disabled, so this only runs if Kratos ever tries to
// register an SSO login; the spike checks that it doesn't.
local claims = std.extVar('claims');
{
  identity: {
    traits: {
      email: claims.email,
    },
  },
}
