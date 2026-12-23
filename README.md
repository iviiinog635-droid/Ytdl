# Descargador de videos

Web privada para descargar videos propios o con permiso.

| Pieza | Función |
|---|---|
| Cloudflare Workers | Publica la web estática |
| Supabase | Login, permisos, cola e historial |
| `worker/` (tu PC o servidor, con Docker) | Ejecuta yt-dlp y FFmpeg |
| Cloudflare R2 | Guarda cada archivo y sirve el enlace temporal |
| GitHub | Código, pruebas y publicación automática |

## Puesta en marcha

1. **Supabase, base de datos.** Ejecuta `supabase/migrations/20261222000000_ytdl.sql` en el editor SQL.
2. **Supabase, usuario.** Crea tu usuario en Authentication con correo y contraseña. Dale acceso:
   ```sql
   insert into public.ytdl_members (user_id)
   select id from auth.users where email = 'TU_CORREO';
   ```
3. **Cloudflare R2.** Crea el bucket `ytdl` y un token de API con lectura y escritura de objetos, limitado a ese bucket.
4. **Worker.** Copia `worker/.env.example` a `worker/.env`, complétalo y ejecuta `docker compose up -d --build`.
   El registro (`docker compose logs worker`) debe mostrar `Worker mi-pc listo`.
5. **GitHub.** Sube el repo y define en Settings > Secrets and variables > Actions:
   - Variables: `VITE_SUPABASE_URL`, `VITE_SUPABASE_PUBLISHABLE_KEY`
   - Secrets: `CLOUDFLARE_API_TOKEN`, `CLOUDFLARE_ACCOUNT_ID`

   Cada push a `main` prueba y publica la web.

`SUPABASE_SECRET_KEY` (`sb_secret_...`) y las claves de R2 van solo en `worker/.env`. Nunca en `web/` ni en GitHub.

## Comportamiento ante fallos

| Situación | Resultado |
|---|---|
| PC apagado | La web funciona y los trabajos esperan en cola |
| El worker se cae a mitad | Otro intento lo recupera tras 5 minutos sin latido; falla al tercer intento. El progreso parcial se pierde |
| `docker compose stop` | El trabajo vuelve a la cola |
| Supabase no responde | El worker reintenta. Si no logra guardar el resultado, borra el archivo de R2 |
| YouTube cambia y yt-dlp falla | `docker compose restart worker` instala la última versión |
| YouTube exige verificación | El trabajo falla con un mensaje. No hay cookies, proxies ni evasión |
| Enlace vencido (24 h) | El archivo se borra de R2. Solo ocurre con el worker encendido |

Cualquiera que tenga un enlace de descarga puede usarlo hasta que venza.

## Límites (en `worker/.env`)

`MAX_DURATION_MIN`, `MAX_FILE_MB`, `LINK_HOURS` (máximo 168) y `R2_BUDGET_MB`, que frena las subidas antes de llegar a los 10 GB gratuitos de R2. Cada usuario puede tener 5 descargas activas.

## Desarrollo

```sh
cd web && cp .env.example .env && npm ci && npm run dev
cd web && npm test
cd worker && pip install -r requirements.txt pytest && python -m pytest
psql BASE_VACIA -f supabase/tests/stub.sql -f supabase/migrations/20261222000000_ytdl.sql -f supabase/tests/rls.sql
```
