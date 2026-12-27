import { ReactNode, useEffect } from 'react';
import { useLocation, useNavigate } from 'react-router';
import { useAuthUser } from '@/hooks/useAuthUser';
import { AddressedSettings } from "@/components/settingsDialog";
import { WhatsNewBanner } from "@/components/whatsNewBanner";
import SidebarLayout from "@/layouts/SidebarLayout";

const MainLayout = ({ children }: { children: ReactNode }) => {
	const user = useAuthUser();
	const navigate = useNavigate();
	const { pathname } = useLocation();
	// The reading page places the banner above its player; the list needs none
	const showsBanner = !pathname.startsWith("/listen/") && pathname !== "/whats-new";

	useEffect(() => {
		if (user) {
			const returnTo = localStorage.getItem("returnAfterSignIn");
			if (returnTo) {
				localStorage.removeItem("returnAfterSignIn");
				navigate(returnTo);
			}
		}
	}, [user, navigate]);

	return (
		<SidebarLayout>
			<main>{children}</main>
			{showsBanner && <WhatsNewBanner bottom="4.5rem" />}
			<AddressedSettings />
		</SidebarLayout>
	)
}

export default MainLayout;
