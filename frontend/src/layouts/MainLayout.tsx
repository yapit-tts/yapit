import { ReactNode, useEffect } from 'react';
import { useNavigate } from 'react-router';
import { useAuthUser } from '@/hooks/useAuthUser';
import { AddressedSettings } from "@/components/settingsDialog";
import { WhatsNewBanner } from "@/components/whatsNewBanner";
import SidebarLayout from "@/layouts/SidebarLayout";

const MainLayout = ({ children }: { children: ReactNode }) => {
	const user = useAuthUser();
	const navigate = useNavigate();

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
			<WhatsNewBanner />
			<AddressedSettings />
		</SidebarLayout>
	)
}

export default MainLayout;
