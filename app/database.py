from supabase import create_client, Client
from app.config import settings

# Client dùng cho thao tác thông thường (tuân thủ RLS)
supabase: Client = create_client(settings.SUPABASE_URL, settings.SUPABASE_ANON_KEY)

# Admin client dùng cho các tác vụ hệ thống (tạo user nhân viên, đối soát)
supabase_admin: Client = create_client(settings.SUPABASE_URL, settings.SUPABASE_SERVICE_ROLE_KEY)