"""Initial documentation content. Loaded once into an empty database; after that the database is the source of truth."""
CATS = [
 ("website", "Website", "How Hunter Domain works and what each page does."),
 ("about", "About playerhunter.gg", "Who builds these projects and why."),
 ("hunter-external", "Hunter External", "The Windows application for Roblox players."),
 ("hunter-client", "Hunter Client", "The upcoming Android project. Coming soon."),
 ("terms-of-service", "Terms of Service", "The rules for using Hunter Domain and its products."),
 ("privacy-policy", "Privacy Policy", "What is stored and why."),
 ("others", "Others", "Official links, notices and general information."),
]
ARTS = []
def A(cat, slug, title, desc, body): ARTS.append((cat, slug, title, desc, body.strip() + "\n"))

DISCORD = "https://discord.com/invite/Vj32Bd7SSY"
PROFILE = "https://discord.com/users/1305029091178844160"
YT = "https://www.youtube.com/@playerhunter_4"

# ---------------- WEBSITE ----------------
A("website","website-overview","Website Overview","What Hunter Domain is.","""
Hunter Domain is the central hub for projects developed under the playerhunter.gg name.

The website brings together project information, downloads, reviews, statistics and other resources in one place.

You can browse the public pages as a guest. A website account connected through Discord is required to download files or submit a review.
""")
A("website","website-navigation","Website Navigation","The pages of the website.","""
The website's main navigation includes:

- Home
- Reviews
- Statistics, with Server Analytics and Download Analytics
- Downloads
- Links
- Documentation
- Profile, available after signing in

On desktop they sit in the sidebar on the left. The sidebar can be collapsed to icons only, and it remembers your choice.

Documentation holds the guides about the website, the projects and the policies.
""")
A("website","website-accounts","Website Accounts","Discord sign-in, passwords and profile information.","""
Hunter Domain website accounts are separate from Hunter External accounts.

To create or access a website account, continue with Discord. The website requests your basic Discord identity and server list. If you are not already in the Hunter Domain support server, the bot can add you during authorization.

On first sign-in, create a website password and retype it to confirm. On later sign-ins, enter the same password after authorizing Discord. The password is stored as a salted PBKDF2 hash, not as readable text. The website does not ask for your email address.

Signed-in users can access file downloads, submit reviews and view their profile. Guests can browse public pages but cannot download files or submit reviews.

The profile shows the Discord username, display name, avatar, banner when available, support-server join information, roles, server list and message counts. Message counts are stored as daily totals only; message text and attachments are not saved. Activity tracking starts when the feature is enabled, so older message totals are not available.

Discord's standard OAuth profile does not provide a user bio. The website therefore shows bio information as unavailable rather than guessing.
""")

A("website","home","Home","The landing page.","""
The Home page shows the Hunter Domain logo, the name and a short introduction. The introduction links to the developer's Discord profile.

Below it you can pick an atmosphere for the whole site: None, Snowfall, Rainy Night, Cosmic, Inferno or Silent Fog. Your choice is saved in your browser.
""")
A("website","reviews","Reviews","Public feedback on the projects.","""
Reviews are public, so anyone can read them without an account.

The top of the page shows the total number of reviews and the average rating. Each review has a name, a star rating from 1 to 5, the written text and the date it was posted.

To submit a review, sign in with Discord. The review uses your Discord display name; guest visitors can read reviews but cannot submit one.
""")
A("website","statistics","Statistics","Community numbers from the Discord server.","""
The Statistics page shows how the Discord community is doing:

- Total members
- Members who joined today
- Members who joined this week
- Members who joined this month
- Members currently online

Two line charts show new members per day over the last 30 days and members online over the last 24 hours.

These numbers are retrieved through the Hunter Discord bot. If the bot cannot be reached, the page shows a dash instead of a number. A dash means the value is unavailable, not zero.

The Statistics navigation expands into two sections: Server Analytics and Download Analytics. Download Analytics shows total recorded downloads, downloads today, this week and this month, plus daily and current-week charts. These counts begin when download tracking is enabled.
""")
A("website","downloads","Downloads","Where to get the projects.","""
The Downloads page lists selected Hunter projects.

Only the latest available version of each project is offered through the official download page. Older versions are not provided.

Sign in with Discord to download a file. Guests can view project descriptions and change-logs, but file requests are checked by the website API as well as the page interface.
""")
A("website","links","Links","Official platforms and communities.","""
The Links page collects the official Hunter-related platforms and communities.

The same links are also listed in [Official Links](#documentation-others--official-links).
""")
A("website","website-administration","Website Administration","How the site is managed.","""
The website is managed through an administrative panel operated by playerhunter.gg. The panel is private and is not part of the public site.

The administrator can manage:

- Website content
- Downloads
- Reviews
- Statistics
- Documentation
- Website settings

The website has a single operator, playerhunter.gg.
""")

# ---------------- ABOUT ----------------
A("about","about-playerhunter-gg","About playerhunter.gg","The developer behind Hunter Domain.","""
playerhunter.gg is an independent developer who enjoys experimenting with AI, programming and technology.

Most projects are built through a mix of AI-assisted development, coding and personal experimentation. Development is something I do alongside student life.

An interest in Roblox, especially Blox Fruits, inspired me to make different tools and projects for PC and mobile players.

## Why I started

I started creating projects because I enjoy working with AI and code.

What began as a personal interest slowly became something bigger. Over time, people started using my projects, sharing feedback and supporting the work. That community support is one of the main reasons I keep developing.

## About Hunter Domain

Hunter Domain is the central hub for my projects. It brings together my tools, applications, updates and other work under one platform.

## My approach

Most of the work is done by myself, and AI-assisted development plays an important part in it. I build things with the resources and knowledge I have, then improve them through experimentation and community feedback.

## My goal

My main goal is to grow a large and active community around my projects.

Most projects are free. Some features are premium because they involve costs, and community donations have also helped cover development expenses.
""")

# ---------------- HUNTER EXTERNAL ----------------
E = "hunter-external"
A(E,"overview","Overview","What Hunter External is.","""
Hunter External is a Windows-oriented project made for Roblox users.

It combines different macros, movement-related features, configuration options and other utilities in one application.

It is developed with AutoHotkey and distributed as an executable with a supporting offset file. You do not need to install AutoHotkey separately.
""")
A(E,"installation","Installation","What you get and what you need.","""
## What is in the package

- The Hunter External executable (.exe)
- A supporting offset file

## Requirements

- A supported Windows environment
- Administrator privileges
- An internet connection, for account authentication and subscription verification
- Roblox, for the Roblox-related features

Always download Hunter External from an official source. See [Official Downloads](#documentation-others--official-downloads).
""")
A(E,"account-access","Account Access","How accounts work.","""
Hunter External uses the Hunter account system. You create your account through the official Hunter Domain Discord bot.

## Registration

Registration asks for:

- Your Discord username
- Your device type
- Account credentials, which are generated for you during registration

## Staying a member

You must remain a member of the official Hunter Domain Discord server to keep using your account.

## Recovery

If you lose access, use the recovery option in the signup channel on the Discord server.
""")
A(E,"free-and-premium","Free & Premium","What each plan includes.","""
## Free

- Quick Launch Roblox
- Soru Macro
- Z-Boost
- Skull Guitar M1 Boost
- Selected macros
- Selected FFlag presets
- Bug reporting, feature requests, macro requests and FAQ-related support

## Premium

Premium includes everything in Free, plus:

- Injector
- Additional macros
- The remaining FFlag presets

Features included in an active Premium subscription do not need to be paid for separately.
""")
A(E,"features","Features","What each feature does.","""
## Quick Launch Roblox

A simple way to launch Roblox.

## Soru Macro

Performs a configured key action after Flash Step.

## Z-Boost

Gives a velocity boost when you activate your configured keybind and perform a move that matches the animation identifier the feature supports.

## Skull Guitar M1 Boost

Gives a velocity boost when you hold Skull Guitar and press the selected keybind.

## In-built TGM

Includes macros that can automatically perform configured sequences of moves.

## Injector

A Premium feature used to inject FFlag configurations.

## Bug reports and requests

You can report bugs, request new features, request macros and ask questions through the available support system. Sending a request does not guarantee it will be implemented.
""")
A(E,"configuration","Configuration","Keybinds and saved settings.","""
You can customize the supported keybinds. Changes are saved automatically.

FFlag presets cannot be customized directly through the application.
""")
A(E,"updates","Updates","How new versions reach you.","""
Hunter External is updated manually.

New versions are released after relevant Roblox updates and other necessary changes. You are notified when a new version is available.

Outdated versions may stop working. If that happens, wait for the updated release and download the latest version from an official source.
""")
A(E,"troubleshooting","Troubleshooting","Common problems and what to try.","""
## Hunter External is not working

The most common cause is an outdated version. Check whether a newer version has been announced and download it from an official source. If you are on the latest version, report the problem through the support system on the Discord server.

## Account authentication fails

Authentication needs an internet connection and a Hunter account. You also need to still be a member of the Hunter Domain Discord server. If you lost your credentials, use the recovery option in the signup channel.

## Premium features are unavailable

Premium features need an active Premium subscription, which is verified online. Check your connection and your subscription status. Keep in mind that Premium is separate for each product.

## Features stop working after a Roblox update

Roblox updates can break features until a new version is released. Wait for the updated release, then download it.

## The application does not start correctly

Run it with administrator privileges, make sure you have everything from the package, and check your internet connection. If it still does not start, report it through the support system.
""")
A(E,"important-notice","Important Notice","Read this before using it.","""
Hunter External interacts with Roblox-related functionality and may involve techniques that Roblox's rules restrict.

Using third-party tools can lead to account restrictions or other consequences.

Hunter External is independently developed and is not an official Roblox product.
""")

# ---------------- HUNTER CLIENT ----------------
C = "hunter-client"
A(C,"overview","Overview","What Hunter Client is.","""
**Status: COMING SOON**

Hunter Client is an upcoming Android project developed under the playerhunter.gg name.

It aims to bring selected Hunter External-style features to mobile players, so they can use functionality similar to what PC users already have.
""")
A(C,"development-status","Development Status","Where the project stands.","""
**COMING SOON**

Hunter Client is currently unreleased and cannot be downloaded.

## Compatibility

- Platform: Android
- Supported executor: Delta only

Other platforms and executors are not confirmed.
""")
A(C,"account-system","Account System","How accounts will work.","""
Hunter Client uses the same account database as Hunter External. You create your account through the Hunter Domain Discord bot.

## Registration

- Your Discord username
- Your device type
- Account credentials generated during registration

## Rules

You must remain a member of the Hunter Domain Discord server.

One account can be used on multiple devices. There is no fixed device limit.
""")
A(C,"account-recovery","Account Recovery","Getting back into your account.","""
Use the recovery option in the signup channel on the Hunter Domain Discord server.
""")
A(C,"free-and-premium","Free & Premium","Plans for Hunter Client.","""
Hunter Client uses the same Free and Premium structure as Hunter External. Premium subscriptions are separate for each product.

## Free

- Selected macros and features

## Premium

- All Free features
- Injector
- Additional macros
- Additional FFlag presets

## Getting Premium

Premium can be purchased or obtained through official giveaways. You can renew before it expires and get a renewal discount, or buy Premium again after it has expired.
""")
A(C,"planned-features","Planned Features","What is intended for release.","""
## Planned

- Soru
- Z-Boost
- Skull Guitar M1 Boost
- Injector

## Not confirmed

- Additional macros

Nothing here is a promise. The final feature set will be published after release.
""")
A(C,"updates","Updates","How update notices will be delivered.","""
Update notifications are planned to be delivered through direct messages from the Hunter Domain Discord bot.

Further details will be published after release.
""")

# ---------------- TERMS & PRIVACY ----------------
A("terms-of-service","terms-of-service","Terms of Service","The rules for using Hunter Domain and its products.","""
## 1. Acceptance of Terms

By using Hunter Domain or any Hunter product, you agree to these terms. If you do not agree, do not use them.

## 2. About Hunter Domain

Hunter Domain is the central hub for projects developed independently by playerhunter.gg. It is not affiliated with Roblox Corporation.

## 3. Acceptable Use

You must not:

- Impersonate playerhunter.gg or Hunter Domain
- Create fake Hunter products to scam others
- Sell Hunter products without permission
- Modify and redistribute Hunter products
- Claim to be the official developer
- Use the community to scam other members

You may:

- Share official download links
- Create videos featuring Hunter products
- Create tutorials
- Share screenshots of products

## 4. Product Usage

You can use Hunter products under these terms. You cannot modify a product in order to redistribute it.

## 5. Roblox Disclaimer

Hunter Domain is not affiliated with Roblox Corporation. Hunter products interact with Roblox-related functionality, and using third-party tools may lead to account restrictions or other consequences.

## 6. Accounts and Access

Hunter accounts are created through the Hunter Domain Discord bot. You must remain a member of the official Discord server to keep using your account.

## 7. Premium Services and Payments

Premium unlocks additional features. Premium subscriptions are separate for each product, and can be purchased or obtained through official giveaways.

All purchases are final and non-refundable.

## 8. Product Updates and Availability

Products are updated manually and outdated versions may stop working. The developer may discontinue a project without prior notice.

## 9. Intellectual Property and Redistribution

Hunter products are created by playerhunter.gg. You may not sell them, or modify and redistribute them. Sharing official download links, making videos and tutorials, and sharing screenshots are allowed.

## 10. Account Suspension

The developer may suspend accounts that violate these terms. A ban from the Discord server results in the suspension of the Hunter accounts associated with it.

## 11. Changes to These Terms

These terms may be updated. The version on this page is the current one.

## 12. Contact

Contact playerhunter.gg through the [Discord server](https://discord.com/invite/Vj32Bd7SSY) or the [Discord profile](https://discord.com/users/1305029091178844160).
""")
A("privacy-policy","privacy-policy","Privacy Policy","What is stored and why.","""
## 1. Introduction

This policy describes what information Hunter Domain and the Hunter account system store, and how it is used.

## 2. Information We Collect

For a Hunter account:

- Discord User ID
- Discord username
- Hunter account username
- Subscription plan
- Registration date
- Device type
- Account recovery history

IP addresses and email addresses are not collected as part of Hunter account registration. Under the current account system design, passwords are not stored.

On the website, a review you submit (your Discord display name, rating and review text) is stored and shown publicly. A separate Hunter Domain website account stores your Discord user ID, username, display name, avatar and banner hashes, server list, support-server roles and join information, and account timestamps. Website passwords are stored as salted PBKDF2 hashes, not in plain text. The site uses a secure session cookie whose token is stored only as a hash.

The website requests Discord identity and server-list access for sign-in and support-server membership. Its OAuth access token is used during authorization and is not stored in the website database. The website does not request an email address. Message activity is stored only as per-user daily counts; message contents, attachments and channel text are not stored. Activity tracking begins when enabled, so historical counts before that date are unavailable. Standard Discord OAuth does not provide a user bio.

Hunter Domain website accounts are separate from the existing Hunter External account system; the two account databases and passwords are not merged.

## 3. How Information Is Used

- Account management
- Authentication
- Subscription verification
- Account recovery
- Security
- Community membership verification

## 4. Information Storage

Account information is stored in the Discord bot database. Only playerhunter.gg has access to it.

Account records are kept indefinitely unless you request deletion.

## 5. Account Deletion

You can request account deletion. When a request is accepted, the stored account information associated with you is removed.

## 6. Information Sharing

Your account information is not shared with other users. Third-party services involved in running the platform are covered below.

## 7. Discord Integration

Hunter accounts depend on Discord. The account system uses your Discord User ID and username, and checks your membership of the official server.

## 8. Cookies and Tracking

The website does not currently use cookies for analytics or tracking. Display preferences, namely the sidebar state and the chosen atmosphere, are saved in your own browser and are not sent to the server.

## 9. Data Security

Account information is accessible only to playerhunter.gg. No further security guarantees are made on this page.

## 10. Third-Party Services

Third-party services, including Discord and hosting providers, may process the information needed to operate the services.

## 11. Changes to This Policy

This policy may be updated. The version on this page is the current one.

## 12. Contact

Contact playerhunter.gg through the [Discord server](https://discord.com/invite/Vj32Bd7SSY) or the [Discord profile](https://discord.com/users/1305029091178844160).
""")

# ---------------- OTHERS ----------------
O = "others"
A(O,"official-links","Official Links","Where to find playerhunter.gg.","""
- Discord server: [discord.com/invite/Vj32Bd7SSY](https://discord.com/invite/Vj32Bd7SSY)
- YouTube: [youtube.com/@playerhunter_4](https://www.youtube.com/@playerhunter_4)
- Discord profile: [discord.com/users/1305029091178844160](https://discord.com/users/1305029091178844160)
""")
A(O,"important-notices","Important Notices","Things worth knowing.","""
Hunter Domain and its projects are independently developed and maintained by playerhunter.gg.

Some projects are experimental. Features may change, become unavailable or stop receiving updates.

Updates on external platforms can affect how a product works.

Only download Hunter products from official Hunter Domain sources.

Community support is available through the official Discord server.
""")
A(O,"independent-development","Independent Development","Who is behind the projects.","""
Every Hunter project is developed and maintained by playerhunter.gg. Hunter Domain is not affiliated with Roblox Corporation.

See [About playerhunter.gg](#documentation-about--about-playerhunter-gg) for the background.
""")
A(O,"experimental-projects","Experimental Projects","Why things can change.","""
Some projects are experimental. Features may change, become unavailable or stop receiving updates. A project may also be discontinued without prior notice.
""")
A(O,"third-party-compatibility","Third-Party Compatibility","Platforms and tools Hunter products depend on.","""
Updates to external platforms can change how a Hunter product behaves, or stop it from working until a new version is released.

Hunter Client is intended for Android and supports the Delta executor only. Other platforms and executors are not confirmed.
""")
A(O,"premium-access","Premium Access","How Premium works across products.","""
Most projects are free. Some features are Premium because they involve costs.

Premium subscriptions are separate for each product. Premium can be purchased or obtained through official giveaways, and can be renewed before it expires with a renewal discount.

All purchases are final and non-refundable. See the [Terms of Service](#documentation-terms-of-service).
""")
A(O,"official-downloads","Official Downloads","Where to download safely.","""
Download Hunter products only from official Hunter Domain sources, such as the Downloads page on this website.

Only the latest available version is provided. Hunter Client is not released yet and is not available for download.
""")
A(O,"community-support","Community Support","Where to get help.","""
Support is available through the official [Discord server](https://discord.com/invite/Vj32Bd7SSY).

You can report bugs, request features and macros, and ask questions there. Submitting a request does not guarantee it will be implemented.
""")
