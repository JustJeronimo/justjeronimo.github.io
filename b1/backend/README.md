# B1 speaking app backend

`b1.ts` is the Supabase Edge Function `b1` in the **drawdown** project (`iwevmoxaovmfofoiherd`), deployed with verify_jwt off.
It reuses the project's `ANTHROPIC_API_KEY` secret. Access: a passcode in `private.b1_settings` (the page reads it from `#code=` in the link and keeps it in localStorage) and a site-wide daily limit (`daily_limit`, default 200) counted in `private.b1_quota` by `public.b1_take_quota(code)`.

Change the code: `update private.b1_settings set code = 'new-code';` then send the new link `https://justjeronimo.github.io/b1/#code=new-code`.
