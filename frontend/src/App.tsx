import { lazy, Suspense } from "react";
import { Navigate, Route, Routes } from "react-router-dom";
import Layout from "./components/Layout";
import { Spinner } from "./components/ui";
import { SiteProvider, useAuth } from "./lib/context";
import Login from "./pages/Login";

const Dashboard = lazy(() => import("./pages/Dashboard"));
const Sites = lazy(() => import("./pages/Sites"));
const Profile = lazy(() => import("./pages/Profile"));
const Audit = lazy(() => import("./pages/Audit"));
const IssueDetail = lazy(() => import("./pages/IssueDetail"));
const PageDetail = lazy(() => import("./pages/PageDetail"));
const PageReport = lazy(() => import("./pages/PageReport"));
const Crawler = lazy(() => import("./pages/Crawler"));
const InternalLinks = lazy(() => import("./pages/InternalLinks"));
const Sitemaps = lazy(() => import("./pages/Sitemaps"));
const Schema = lazy(() => import("./pages/Schema"));
const PageSpeed = lazy(() => import("./pages/PageSpeed"));
const International = lazy(() => import("./pages/International"));
const Local = lazy(() => import("./pages/Local"));
const Keywords = lazy(() => import("./pages/Keywords"));
const AiKeywords = lazy(() => import("./pages/AiKeywords"));
const Serp = lazy(() => import("./pages/Serp"));
const Content = lazy(() => import("./pages/Content"));
const Competitors = lazy(() => import("./pages/Competitors"));
const Backlinks = lazy(() => import("./pages/Backlinks"));
const BacklinkOverview = lazy(() => import("./pages/backlinks/Overview"));
const BacklinkGaps = lazy(() => import("./pages/backlinks/Gaps"));
const LinkOpportunities = lazy(() => import("./pages/backlinks/Opportunities"));
const BacklinkStrategy = lazy(() => import("./pages/backlinks/Strategy"));
const Outreach = lazy(() => import("./pages/backlinks/Outreach"));
const BacklinkSources = lazy(() => import("./pages/backlinks/Sources"));
const BacklinkImports = lazy(() => import("./pages/backlinks/Imports"));
const SearchConsole = lazy(() => import("./pages/SearchConsole"));
const Monitoring = lazy(() => import("./pages/Monitoring"));
const Reports = lazy(() => import("./pages/Reports"));
const AiProviders = lazy(() => import("./pages/AiProviders"));
const Agent = lazy(() => import("./pages/Agent"));
const GrowthPlan = lazy(() => import("./pages/GrowthPlan"));
const Strategies = lazy(() => import("./pages/Strategies"));
const SeoStrategy = lazy(() => import("./pages/SeoStrategy"));
const Recommendations = lazy(() => import("./pages/Recommendations"));
const Optimization = lazy(() => import("./pages/Optimization"));
const WordPress = lazy(() => import("./pages/WordPress"));
const Changes = lazy(() => import("./pages/Changes"));
const Comparison = lazy(() => import("./pages/Comparison"));
const Plugins = lazy(() => import("./pages/Plugins"));
const Settings = lazy(() => import("./pages/Settings"));
const DataSources = lazy(() => import("./pages/DataSources"));

export default function App() {
  const { user, loading } = useAuth();
  if (loading) return <Spinner label="Starting…" />;
  if (!user) return <Login />;
  return (
    <SiteProvider>
      <Layout>
        <Suspense fallback={<Spinner />}>
          <Routes>
            <Route path="/" element={<Dashboard />} />
            <Route path="/sites" element={<Sites />} />
            <Route path="/profile" element={<Profile />} />
            <Route path="/audit" element={<Audit />} />
            <Route path="/audit/issues/:ruleId" element={<IssueDetail />} />
            <Route path="/pages/:crawlId/:pageId" element={<PageDetail />} />
            <Route path="/page-report" element={<PageReport />} />
            <Route path="/crawler" element={<Crawler />} />
            <Route path="/internal-links" element={<InternalLinks />} />
            <Route path="/sitemaps" element={<Sitemaps />} />
            <Route path="/schema" element={<Schema />} />
            <Route path="/pagespeed" element={<PageSpeed />} />
            <Route path="/international" element={<International />} />
            <Route path="/local" element={<Local />} />
            <Route path="/keywords" element={<Keywords />} />
            <Route path="/ai-keywords" element={<AiKeywords />} />
            <Route path="/serp" element={<Serp />} />
            <Route path="/content" element={<Content />} />
            <Route path="/competitors" element={<Competitors />} />
            <Route path="/backlinks" element={<BacklinkOverview />} />
            <Route path="/backlinks/profile" element={<Backlinks />} />
            <Route path="/backlinks/gaps" element={<BacklinkGaps />} />
            <Route path="/backlinks/opportunities" element={<LinkOpportunities />} />
            <Route path="/backlinks/strategy" element={<BacklinkStrategy />} />
            <Route path="/backlinks/outreach" element={<Outreach />} />
            <Route path="/backlinks/sources" element={<BacklinkSources />} />
            <Route path="/backlinks/imports" element={<BacklinkImports />} />
            <Route path="/search-console" element={<SearchConsole />} />
            <Route path="/monitoring" element={<Monitoring />} />
            <Route path="/reports" element={<Reports />} />
            <Route path="/agent" element={<Agent />} />
            <Route path="/growth" element={<GrowthPlan />} />
            <Route path="/strategies" element={<Strategies />} />
            <Route path="/strategy" element={<SeoStrategy />} />
            <Route path="/recommendations" element={<Recommendations />} />
            <Route path="/optimization" element={<Optimization />} />
            <Route path="/wordpress" element={<WordPress />} />
            <Route path="/changes" element={<Changes />} />
            <Route path="/comparison" element={<Comparison />} />
            <Route path="/plugins" element={<Plugins />} />
            <Route path="/ai-providers" element={<AiProviders />} />
            <Route path="/settings" element={<Settings />} />
            <Route path="/settings/data-sources" element={<DataSources />} />
            <Route path="*" element={<Navigate to="/" replace />} />
          </Routes>
        </Suspense>
      </Layout>
    </SiteProvider>
  );
}