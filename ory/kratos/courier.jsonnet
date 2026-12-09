// The body Kratos's HTTP courier posts to the app for each message
// (kratos.yml `courier.http`, plan §3.5). Only what the app needs to render
// and deliver it: not Kratos's own rendering, the identity's traits or the
// user's request headers, which Kratos would otherwise send too.
function(ctx)
  local data = if std.objectHas(ctx, "template_data") && ctx.template_data != null then ctx.template_data else {};
  local get(key) = if std.objectHas(data, key) then data[key] else null;
  {
    template_type: ctx.template_type,
    recipient: ctx.recipient,
    identity_id: if get("identity") != null then get("identity").id else null,
    recovery_code: get("recovery_code"),
    expires_in_minutes: get("expires_in_minutes"),
  }
