import "@/index.css";
import React from "react";
import { BrowserRouter, Routes, Route } from "react-router-dom";
import { Toaster } from "sonner";
import { I18nProvider } from "@/lib/i18n";
import { AuthProvider } from "@/context/AuthContext";
import { CartProvider } from "@/context/CartContext";
import { LiveHome, LiveRoom, ClientLiveBids } from "@/pages/Live";
import { MerchantLives, MerchantLiveControl } from "@/pages/LiveManage";
import { LiveOverlay, MerchantDestinations } from "@/pages/LiveCast";
import { MerchantAutoLives } from "@/pages/LiveAuto";
import AutoPlayer, { AutoSecondScreen } from "@/pages/AutoPlayer";
import { AdminLive } from "@/pages/LiveAdmin";
import { PrivateClientProvider } from "@/context/PrivateClientContext";
import { CurrencyProvider } from "@/context/CurrencyContext";
import { PublicLayout, ProtectedRoute } from "@/components/common";

import Home from "@/pages/Home";
import { Products, Shops, ShopDetail, ProductDetail, Cart, Checkout, StaticPage } from "@/pages/Public";
import { Login, Register, ForgotPassword, ResetPassword, ConfirmDeletion, CompletePartnerInvitation, Unsubscribe } from "@/pages/Auth";
import {
  ClientLayout, ClientOverview, ClientOrders, ClientWallet, ClientWithdrawals,
  ClientInvitation, ClientProfile, ClientFavorites, ClientPrivateClient, ClientScan,
} from "@/pages/Client";
import {
  MerchantLayout, MerchantOnboarding, MerchantOverview, MerchantProducts, MerchantOrders,
  MerchantCustomers, MerchantStock, MerchantStats, MerchantPromotions, MerchantLoyalty,
  MerchantOpportunities, MerchantSettings, MerchantDailyOffers,
} from "@/pages/Merchant";
import { MerchantSourcing } from "@/pages/MerchantSourcing";
import { MerchantOffers } from "@/pages/MerchantOffers";
import { MerchantSourcingSearch } from "@/pages/MerchantSourcingSearch";
import { MerchantSourcingOrders } from "@/pages/MerchantSourcingOrders";
import {
  AdminLayout, AdminOverview, AdminShops, AdminMyShopRequest, AdminUsers, AdminWithdrawals, AdminOrders,
  AdminAudit, AdminCountries, AdminStaff, AdminSecurity, AdminApprovals, AdminLoginJournal,
  AdminProducts, AdminReports, AdminReviews, AdminPayouts, AdminCarriers, AdminReporting, AdminStatistics, AdminGlobalSettings, AdminEarnings,
} from "@/pages/Admin";
import { AdminLogistics } from "@/components/AdminLogistics";
import { AdminDeliveryTariffs } from "@/components/DeliveryModes";
import { AdminPricing } from "@/components/AdminPricing";
import { AdminSourcing } from "@/components/AdminSourcing";
import { AdminOps } from "@/components/AdminOps";
import { CountryDisabledBanner } from "@/components/PayApiPicker";
import { AccountSettings } from "@/components/AccountSettings";
import { AdminCategories } from "@/components/AdminCategories";
import { AdminAccountDeletions } from "@/components/AdminAccountDeletions";
import { PartnerLayout, PartnerScan, PartnerParcels, PartnerRelayPoints, PartnerMessages } from "@/pages/Partner";

function App() {
  return (
    <I18nProvider>
      <AuthProvider>
        <CurrencyProvider>
        <CartProvider>
          <PrivateClientProvider>
          <Toaster position="top-right" richColors />
          <CountryDisabledBanner />
          <BrowserRouter>
            <Routes>
              <Route path="/live-overlay/:id" element={<LiveOverlay />} />
              <Route element={<PublicLayout />}>
                <Route path="/" element={<Home />} />
                <Route path="/products" element={<Products />} />
                <Route path="/products/:id" element={<ProductDetail />} />
                <Route path="/live" element={<LiveHome />} />
                <Route path="/live/:id" element={<LiveRoom />} />
                <Route path="/shops" element={<Shops />} />
                <Route path="/shops/:id" element={<ShopDetail />} />
                <Route path="/cart" element={<Cart />} />
                <Route path="/faq" element={<StaticPage kind="faq" />} />
                <Route path="/contact" element={<StaticPage kind="contact" />} />
                <Route path="/terms" element={<StaticPage kind="terms" />} />
                <Route path="/terms/merchant" element={<StaticPage kind="merchant_terms" />} />
                <Route path="/privacy" element={<StaticPage kind="privacy" />} />
              </Route>

              <Route path="/login" element={<Login />} />
              <Route path="/register" element={<Register />} />
              <Route path="/partner/complete-invitation" element={<CompletePartnerInvitation />} />
              <Route path="/forgot-password" element={<ForgotPassword />} />
              <Route path="/reset-password" element={<ResetPassword />} />
              <Route path="/unsubscribe" element={<Unsubscribe />} />
              <Route path="/confirm-deletion" element={<ConfirmDeletion />} />

              <Route element={<ProtectedRoute roles={["CLIENT", "MERCHANT", "ADMIN", "SUPER_ADMIN"]} />}>
                <Route element={<PublicLayout />}>
                  <Route path="/checkout" element={<Checkout />} />
                </Route>
              </Route>

              {/* Client */}
              <Route element={<ProtectedRoute roles={["CLIENT"]} />}>
                <Route path="/account" element={<ClientLayout />}>
                  <Route index element={<ClientOverview />} />
                  <Route path="live-bids" element={<ClientLiveBids />} />
                  <Route path="orders" element={<ClientOrders />} />
                  <Route path="favorites" element={<ClientFavorites />} />
                  <Route path="private-client" element={<ClientPrivateClient />} />
                  <Route path="scan" element={<ClientScan />} />
                  <Route path="wallet" element={<ClientWallet />} />
                  <Route path="withdrawals" element={<ClientWithdrawals />} />
                  <Route path="invitation" element={<ClientInvitation />} />
                  <Route path="profile" element={<ClientProfile />} />
                  <Route path="security" element={<AccountSettings />} />
                </Route>
              </Route>

              {/* Merchant */}
              <Route element={<ProtectedRoute roles={["MERCHANT"]} />}>
                <Route path="/merchant/onboarding" element={<MerchantOnboarding />} />
                <Route path="/merchant" element={<MerchantLayout />}>
                  <Route index element={<MerchantOverview />} />
                  <Route path="products" element={<MerchantProducts />} />
                  <Route path="lives" element={<MerchantLives />} />
                  <Route path="auto-lives" element={<MerchantAutoLives />} />
                  <Route path="auto-lives/:id" element={<AutoPlayer />} />
                  <Route path="auto-lives/:id/second" element={<AutoSecondScreen />} />
                  <Route path="live-destinations" element={<MerchantDestinations />} />
                  <Route path="lives/:id/control" element={<MerchantLiveControl />} />
                  <Route path="orders" element={<MerchantOrders />} />
                  <Route path="customers" element={<MerchantCustomers />} />
                  <Route path="opportunities" element={<MerchantOpportunities />} />
                  <Route path="stock" element={<MerchantStock />} />
                  <Route path="stats" element={<MerchantStats />} />
                  <Route path="loyalty" element={<MerchantLoyalty />} />
                  <Route path="promotions" element={<MerchantPromotions />} />
                  <Route path="daily-offers" element={<MerchantDailyOffers />} />
                  <Route path="sourcing" element={<MerchantSourcing />} />
                  <Route path="offers" element={<MerchantOffers />} />
                  <Route path="sourcing-search" element={<MerchantSourcingSearch />} />
                  <Route path="sourcing-orders" element={<MerchantSourcingOrders />} />
                  <Route path="settings" element={<MerchantSettings />} />
                  <Route path="account" element={<AccountSettings />} />
                </Route>
              </Route>

              {/* Admin & staff (Module 1 & 9 RBAC) */}
              <Route element={<ProtectedRoute roles={["ADMIN", "SUPER_ADMIN", "SHOP_ADMIN", "PRODUCT_MANAGER", "ORDER_MANAGER", "MODERATOR", "ACCOUNTANT"]} />}>
                <Route path="/admin" element={<AdminLayout />}>
                  <Route index element={<AdminOverview />} />
                  <Route path="live" element={<AdminLive />} />
                  <Route path="shops" element={<AdminShops />} />
                  <Route element={<ProtectedRoute roles={["ADMIN"]} />}>
                    <Route path="my-shop-request" element={<AdminMyShopRequest />} />
                  </Route>
                  <Route path="products" element={<AdminProducts />} />
                  <Route path="reports" element={<AdminReports />} />
                  <Route path="reviews" element={<AdminReviews />} />
                  <Route path="users" element={<AdminUsers />} />
                  <Route path="orders" element={<AdminOrders />} />
                  <Route path="reporting" element={<AdminReporting />} />
                  <Route path="statistics" element={<AdminStatistics />} />
                  <Route path="withdrawals" element={<AdminWithdrawals />} />
                  <Route path="payouts" element={<AdminPayouts />} />
                  <Route path="earnings" element={<AdminEarnings />} />
                  <Route path="approvals" element={<AdminApprovals />} />
                  <Route path="staff" element={<AdminStaff />} />
                  <Route path="security" element={<AdminSecurity />} />
                  <Route path="journal" element={<AdminLoginJournal />} />
                  <Route path="countries" element={<AdminCountries />} />
                  <Route path="settings-global" element={<AdminGlobalSettings />} />
                  <Route path="carriers" element={<AdminCarriers />} />
                  <Route path="logistics" element={<AdminLogistics />} />
                  <Route path="delivery-tariffs" element={<AdminDeliveryTariffs />} />
                  <Route path="pricing" element={<AdminPricing />} />
                  <Route path="sourcing" element={<AdminSourcing />} />
                  <Route path="ops" element={<AdminOps />} />
                  <Route path="audit" element={<AdminAudit />} />
                  <Route path="categories" element={<AdminCategories />} />
                  <Route path="account-deletions" element={<AdminAccountDeletions />} />
                  <Route path="account" element={<AccountSettings />} />
                </Route>
              </Route>

              <Route element={<ProtectedRoute roles={["RELAY_MANAGER", "CARRIER_AGENT"]} />}>
                <Route path="/partner" element={<PartnerLayout />}>
                  <Route index element={<PartnerScan />} />
                  <Route path="parcels" element={<PartnerParcels />} />
                  <Route path="relay-points" element={<PartnerRelayPoints />} />
                  <Route path="messages" element={<PartnerMessages />} />
                  <Route path="account" element={<AccountSettings />} />
                </Route>
              </Route>
            </Routes>
          </BrowserRouter>
          </PrivateClientProvider>
        </CartProvider>
        </CurrencyProvider>
      </AuthProvider>
    </I18nProvider>
  );
}

export default App;
