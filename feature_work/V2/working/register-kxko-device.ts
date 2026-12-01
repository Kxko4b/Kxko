import { createClient } from "https://esm.sh/@supabase/supabase-js@2";

const cors = {
  "Access-Control-Allow-Origin": "*",
  "Access-Control-Allow-Headers": "authorization, apikey, content-type",
  "Access-Control-Allow-Methods": "POST, DELETE, OPTIONS",
};
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), {
  status, headers: { ...cors, "Content-Type": "application/json", "Cache-Control": "no-store" },
});

Deno.serve(async (request: Request) => {
  if (request.method === "OPTIONS") return new Response("ok", { headers: cors });
  if (!["POST", "DELETE"].includes(request.method)) return json({ error: "POST or DELETE required" }, 405);
  try {
    const url = Deno.env.get("SUPABASE_URL");
    const serviceKey = Deno.env.get("SUPABASE_SERVICE_ROLE_KEY");
    const apiKey = request.headers.get("apikey") ?? "";
    const auth = request.headers.get("authorization") ?? "";
    const accessToken = auth.replace(/^Bearer\s+/i, "");
    if (!url || !serviceKey || !apiKey || !accessToken) return json({ error: "Sign-in required" }, 401);

    const userClient = createClient(url, apiKey, { auth: { persistSession: false, autoRefreshToken: false } });
    const { data: { user }, error: authError } = await userClient.auth.getUser(accessToken);
    if (authError || !user) return json({ error: "Sign-in required" }, 401);

    const body = request.method === "POST" ? await request.json() : {};
    const token = request.method === "POST" ? body?.token : request.headers.get("x-phone-token");
    if (typeof token !== "string" || token.length < 20 || token.length > 4096) return json({ error: "Invalid phone token" }, 400);

    const admin = createClient(url, serviceKey, { auth: { persistSession: false, autoRefreshToken: false } });
    if (request.method === "POST") {
      const { error } = await admin.from("fcm_devices").upsert(
        { token, owner_id: user.id, app_id: "kxko-brief", updated_at: new Date().toISOString() },
        { onConflict: "token" },
      );
      if (error) throw error;
      return json({ success: true });
    }

    const { error } = await admin.from("fcm_devices").delete().eq("token", token).eq("owner_id", user.id).eq("app_id", "kxko-brief");
    if (error) throw error;
    return json({ success: true });
  } catch (error) {
    console.error("Kxko device registration failed", error);
    return json({ error: "Device registration failed" }, 400);
  }
});
