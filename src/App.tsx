import { useEffect } from 'react';
import { BrowserRouter, Link, Route, Routes, useLocation } from 'react-router-dom';
import { SessionProvider } from './contexts/SessionContext';
import Navbar from './components/Navbar';
import Footer from './components/Footer';
import Landing from './pages/Landing';
import Studio from './pages/Studio';
import ProjectDetail from './pages/ProjectDetail';
import VoicesPage from './pages/VoicesPage';
import PricingPage from './pages/PricingPage';
import SettingsPage from './pages/SettingsPage';
import AdminHealthPage from './pages/AdminHealthPage';

function ScrollToTop() {
  const { pathname } = useLocation();
  useEffect(() => { window.scrollTo(0, 0); }, [pathname]);
  return null;
}

function NotFound() {
  return (
    <div className='flex min-h-[60vh] flex-col items-center justify-center bg-[#07070f] px-4 text-center'>
      <p className='font-display text-6xl font-bold text-white'>404</p>
      <p className='mt-2 text-slate-400'>This scene ended up on the cutting-room floor.</p>
      <Link to='/' className='mt-6 rounded-xl bg-gradient-to-r from-violet-500 to-fuchsia-500 px-6 py-3 text-sm font-bold text-white'>Back home</Link>
    </div>
  );
}

export default function App() {
  return (
    <SessionProvider>
      <BrowserRouter>
        <ScrollToTop />
        <div className='min-h-screen bg-[#07070f] font-sans text-slate-200'>
          <Navbar />
          <Routes>
            <Route path='/' element={<Landing />} />
            <Route path='/studio' element={<Studio />} />
            <Route path='/studio/:id' element={<ProjectDetail />} />
            <Route path='/voices' element={<VoicesPage />} />
            <Route path='/pricing' element={<PricingPage />} />
            <Route path='/settings' element={<SettingsPage />} />
            <Route path='/admin/health' element={<AdminHealthPage />} />
            <Route path='*' element={<NotFound />} />
          </Routes>
          <Footer />
        </div>
      </BrowserRouter>
    </SessionProvider>
  );
}
