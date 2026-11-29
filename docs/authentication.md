# Authentication and admin access

The API issues signed HS256 JWTs at registration and login. Access tokens expire
after 30 minutes. New accounts always receive the `user` role.

Set a private `JWT_SECRET` of at least 32 bytes in the Compose `.env` file. For
example, generate one with:

```powershell
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

For an existing PostgreSQL volume, apply the role migration once:

```powershell
docker compose exec -T postgres psql -U concert -d concert -f /docker-entrypoint-initdb.d/003_user_roles.sql
```

To grant admin access, first register the account normally, then promote its
email using a database administrator connection:

```sql
UPDATE users
SET role = 'admin'
WHERE email = lower(trim('admin@example.com'));
```

After a role change, the user must sign in again to receive a token with the
updated role. Admins can list users, list all orders, and create or update
events. Users can access only their own orders and tickets.
