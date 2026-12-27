import { lazy, Suspense, useLayoutEffect } from "react";
import { Navigate, Routes, Route, useLocation } from "react-router";
import { Loader2 } from "lucide-react";
import MainLayout from "../layouts/MainLayout";
import TextInputPage from "@/pages/TextInputPage";
import UrlCatchAllPage from "@/pages/UrlCatchAllPage";
import { useAuth } from "@/hooks/useAuthUser";
import { ChunkErrorBoundary } from "@/components/ChunkErrorBoundary";
import { titleOf } from "@/publicPages";

const PlaybackPage = lazy(() => import("@/pages/PlaybackPage"));
const SubscriptionPage = lazy(() => import("@/pages/SubscriptionPage"));
const TipsPage = lazy(() => import("@/pages/TipsPage"));
const AccountPage = lazy(() => import("@/pages/AccountPage"));
const AboutPage = lazy(() => import("@/pages/AboutPage"));
const WhatsNewPage = lazy(() => import("@/pages/WhatsNewPage"));
const CheckoutSuccessPage = lazy(() => import("@/pages/CheckoutSuccessPage"));
const CheckoutCancelPage = lazy(() => import("@/pages/CheckoutCancelPage"));
const TermsPage = lazy(() => import("@/pages/TermsPage"));
const PrivacyPage = lazy(() => import("@/pages/PrivacyPage"));
const BotPage = lazy(() => import("@/pages/BotPage"));
const BatchStatusPage = lazy(() => import("@/pages/BatchStatusPage"));
const SignInPage = lazy(() => import("@/pages/auth/SignInPage"));
const EmailLinkPage = lazy(() => import("@/pages/auth/EmailLinkPage"));

function Loading() {
	return (
		<div className="flex items-center justify-center min-h-[50vh]">
			<Loader2 className="h-6 w-6 animate-spin text-muted-foreground" />
		</div>
	);
}

function Lazy({ children }: { children: React.ReactNode }) {
	return (
		<ChunkErrorBoundary>
			<Suspense fallback={<Loading />}>{children}</Suspense>
		</ChunkErrorBoundary>
	);
}

const AppRoutes = () => {
	const { authEnabled } = useAuth();
	const { pathname } = useLocation();
	// A layout effect, so that a page's own title (PlaybackPage sets the document's) comes after it
	useLayoutEffect(() => {
		document.title = titleOf(pathname);
	}, [pathname]);
	return (
	<Routes>
		{authEnabled && (
			<>
				<Route path="/auth/sign-in" element={<Lazy><SignInPage /></Lazy>} />
				<Route path="/auth/email" element={<Lazy><EmailLinkPage /></Lazy>} />
				{/* Bookmarks and links in older emails point at /handler/sign-in and its siblings */}
				<Route path="/handler/*" element={<Navigate to="/auth/sign-in" replace />} />
			</>
		)}
		<Route
			path="/"
			element={
				<MainLayout>
					<TextInputPage />
				</MainLayout>
			}
		/>
		<Route
			path="/listen/:documentId"
			element={
				<MainLayout>
					<Lazy><PlaybackPage /></Lazy>
				</MainLayout>
			}
		/>
		<Route
			path="/batch/:contentHash"
			element={
				<MainLayout>
					<Lazy><BatchStatusPage /></Lazy>
				</MainLayout>
			}
		/>
		{authEnabled && (
			<>
				<Route
					path="/pricing"
					element={
						<MainLayout>
							<Lazy><SubscriptionPage /></Lazy>
						</MainLayout>
					}
				/>
				<Route
					path="/subscription"
					element={
						<MainLayout>
							<Lazy><SubscriptionPage /></Lazy>
						</MainLayout>
					}
				/>
				<Route
					path="/checkout/success"
					element={
						<MainLayout>
							<Lazy><CheckoutSuccessPage /></Lazy>
						</MainLayout>
					}
				/>
				<Route
					path="/checkout/cancel"
					element={
						<MainLayout>
							<Lazy><CheckoutCancelPage /></Lazy>
						</MainLayout>
					}
				/>
			</>
		)}
		<Route
			path="/tips"
			element={
				<MainLayout>
					<Lazy><TipsPage /></Lazy>
				</MainLayout>
			}
		/>
		<Route
			path="/account"
			element={
				<MainLayout>
					<Lazy><AccountPage /></Lazy>
				</MainLayout>
			}
		/>
		<Route
			path="/about"
			element={
				<MainLayout>
					<Lazy><AboutPage /></Lazy>
				</MainLayout>
			}
		/>
		<Route
			path="/whats-new"
			element={
				<MainLayout>
					<Lazy><WhatsNewPage /></Lazy>
				</MainLayout>
			}
		/>
		<Route path="/terms" element={<Lazy><TermsPage /></Lazy>} />
		<Route path="/privacy" element={<Lazy><PrivacyPage /></Lazy>} />
		<Route path="/bot" element={<Lazy><BotPage /></Lazy>} />
		<Route path="*" element={<UrlCatchAllPage />} />
	</Routes>
	);
};

export default AppRoutes;
