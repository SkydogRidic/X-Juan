import { Link, Navigate, Route, Routes } from 'react-router-dom';
import { RequireAuth } from './admin/RequireAuth';
import { AdminLayout } from './admin/AdminLayout';
import { Login } from './admin/Login';
import { Dashboard } from './admin/Dashboard';
import { Knowledge } from './admin/Knowledge';
import { AvatarConfig } from './admin/AvatarConfig';
import { Models } from './admin/Models';
import { Skills } from './admin/Skills';
import { Voices } from './admin/Voices';
import { Reports } from './admin/Reports';
import { Screen } from './admin/Screen';
import { System } from './admin/System';
import { VisitorShell } from './visitor/VisitorShell';
import { Welcome } from './visitor/Welcome';
import { Chat } from './visitor/Chat';
import { RoutePlanPage as RoutePlan } from './visitor/RoutePlan';
import { Locate } from './visitor/Locate';
import { Attraction } from './visitor/Attraction';
import { EntryPage } from './EntryPage';

function NotFound() {
  return (
    <div className="card" style={{ margin: '60px auto', maxWidth: 420, textAlign: 'center', padding: 40 }}>
      <h1 style={{ fontSize: 22 }}>页面走丢了</h1>
      <p style={{ color: '#64748b', margin: '12px 0 20px' }}>这条导览路线还没有开放。</p>
      <Link to="/" className="btn btn-primary" style={{ display: 'inline-flex', textDecoration: 'none' }}>
        回到入口页
      </Link>
    </div>
  );
}

export function App() {
  return (
    <Routes>
      <Route path="/" element={<EntryPage />} />
      {/* 旧书签：游客端联调台已收进管理端「数字人」页。 */}
      <Route path="/visitor/avatar-lab" element={<Navigate to="/admin/avatar" replace />} />

      <Route path="/visitor" element={<VisitorShell />}>
        <Route index element={<Navigate to="/visitor/welcome" replace />} />
        <Route path="welcome" element={<Welcome />} />
        <Route path="chat" element={<Chat />} />
        <Route path="route" element={<RoutePlan />} />
        <Route path="locate" element={<Locate />} />
        <Route path="poi/:attractionId" element={<Attraction />} />
      </Route>

      <Route path="/admin/login" element={<Login />} />
      <Route
        path="/admin"
        element={
          <RequireAuth>
            <AdminLayout />
          </RequireAuth>
        }
      >
        <Route index element={<Navigate to="/admin/dashboard" replace />} />
        <Route path="dashboard" element={<Dashboard />} />
        <Route path="knowledge" element={<Knowledge />} />
        <Route path="avatar" element={<AvatarConfig />} />
        <Route path="voices" element={<Voices />} />
        <Route path="skills" element={<Skills />} />
        <Route path="models" element={<Models />} />
        <Route path="reports" element={<Reports />} />
        <Route path="system" element={<System />} />
      </Route>

      <Route
        path="/admin/screen"
        element={
          <RequireAuth>
            <Screen />
          </RequireAuth>
        }
      />

      <Route path="*" element={<NotFound />} />
    </Routes>
  );
}
