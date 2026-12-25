#!/usr/bin/env python3
"""Compile and exercise empty dedicated-server idle pausing and POSIX async sleep."""

from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

from async_drop_client_contract import function_body
from presentation_clock_ownership import definition


ROOT = Path(__file__).resolve().parents[2]


def require(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


SERVER_SUPPORT = r'''
#include <algorithm>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <deque>
#include <functional>
#include <stdexcept>
#include <string>
#include <unordered_map>
#include <vector>
#include <vector>

#define ID_INLINE inline
using byte = unsigned char;

constexpr int MAX_ASYNC_CLIENTS = 32;
constexpr int MAX_MESSAGE_SIZE = 256;
constexpr int MAX_USERCMD_BACKUP = 64;
constexpr int CVAR_NETWORKSYNC = 1;
constexpr int CVAR_USERINFO = 2;
constexpr int PING_RESEND_TIME = 500;
constexpr int PENDING_USERINFO_RESERVE_BYTES = 256;

template <typename T>
T Min( T a, T b ) { return a < b ? a : b; }
template <typename T>
T Max( T a, T b ) { return a > b ? a : b; }

namespace idMath {
inline int ClampInt( int min, int max, int value ) {
    if ( value < min ) return min;
    if ( value > max ) return max;
    return value;
}
}

enum netadrtype_t { NA_BAD = 0, NA_IP, NA_BOT };
struct netadr_t { netadrtype_t type = NA_IP; int port = 0; };
enum serverClientState_t { SCS_FREE = 0, SCS_ZOMBIE, SCS_PUREWAIT, SCS_CONNECTED, SCS_INGAME };
enum allowReply_t { ALLOW_YES = 0, ALLOW_BADPASS, ALLOW_NOTYET, ALLOW_NO };

struct idStr {
    std::string value;
    const char *c_str() const { return value.c_str(); }
};
struct idDict {
    void Set( const char *, const char * ) {}
};
struct idBitMsg {
    const byte *data = nullptr;
    int size = 0;
    void Init( byte *buf, int ) { data = buf; }
    void SetSize( int s ) { size = s; }
    void BeginReading() {}
};
struct usercmd_t {};
struct gameReturn_t { const char *sessionCommand = ""; };

struct TestCVar {
    int intVal = 0;
    bool modified = false;
    int GetInteger() const { return intVal; }
    bool GetBool() const { return intVal != 0; }
    const char *GetString() const { return intVal ? "1" : "0"; }
    void SetBool( bool b ) { intVal = b ? 1 : 0; }
    bool IsModified() const { return modified; }
    void ClearModified() { modified = false; }
};

struct TestCVarSystem {
    int modifiedFlags = 0;
    std::unordered_map<std::string, std::string> values;
    idDict scratch;

    void Set( const char *name, const char *value ) { values[ name ] = value; }
    void SetInt( const char *name, int value ) { values[ name ] = std::to_string( value ); }
    bool GetCVarBool( const char *name ) const {
        auto it = values.find( name );
        return it != values.end() && !it->second.empty() && std::atoi( it->second.c_str() ) != 0;
    }
    int GetCVarInteger( const char *name ) const {
        auto it = values.find( name );
        return it == values.end() ? 0 : std::atoi( it->second.c_str() );
    }
    const char *GetCVarString( const char *name ) const {
        auto it = values.find( name );
        return it == values.end() ? "" : it->second.c_str();
    }
    int GetModifiedFlags() const { return modifiedFlags; }
    void ClearModifiedFlags( int flags ) { modifiedFlags &= ~flags; }
    idDict *MoveCVarsToDict( int ) { return &scratch; }
};
static TestCVarSystem cvarStore, *cvarSystem = &cvarStore;

static int simClockMs = 0;
static int Sys_Milliseconds() { return simClockMs; }

struct TestCommon {
    int GetUserCmdMSec() const { return 16; }
    int GetUserCmdDeltaMsec( int frame ) const { return ( frame % 3 == 0 ) ? 16 : 17; }
    void Printf( const char *, ... ) {}
};
static TestCommon commonStore, *common = &commonStore;

struct TestSession {
    struct { idDict serverInfo; } mapSpawnData;
};
static TestSession sessLocal;

struct TestMVD {
    bool recording = false;
    bool IsRecording() const { return recording; }
};

struct idAsyncNetwork {
    static TestCVar serverDedicated;
    static TestCVar idleServer;
    static TestCVar serverMaxClientRate;
    static TestCVar serverSnapshotDelay;
    static TestMVD multiViewDemo;
    static void ExecuteSessionCommand( const char * ) {}
};
TestCVar idAsyncNetwork::serverDedicated{ 1, false };
TestCVar idAsyncNetwork::idleServer{ 0, false };
TestCVar idAsyncNetwork::serverMaxClientRate{ 16000, false };
TestCVar idAsyncNetwork::serverSnapshotDelay{ 50, false };
TestMVD idAsyncNetwork::multiViewDemo{};

static TestCVar com_showAsyncStats{ 0, false };

struct TestChannel {
    netadr_t remote{};
    netadr_t GetRemoteAddress() const { return remote; }
    void SetMaxOutgoingRate( int ) {}
    int GetMaxOutgoingRate() const { return 16000; }
    bool UnsentFragmentsLeft() const { return false; }
    bool ReadyToSend( int ) const { return true; }
};

struct serverClient_t {
    serverClientState_t clientState = SCS_FREE;
    bool dropPending = false;
    TestChannel channel{};
    int clientRate = 16000;
    unsigned int pendingUserInfo = 0;
    int lastPingTime = 0;
    int lastSnapshotGameFrame = 0;
    int statsSnapshotsSent = 0;
    int statsSnapshotBytes = 0;
    int statsSendsRefusedByRate = 0;
    int statsLateUsercmds = 0;
};

struct ScheduledPacket {
    int arrivalMs = 0;
    byte kind = 0;
};

struct TestPort {
    int port = 27719;
    std::deque<ScheduledPacket> packets;
    std::vector<int> blockingTimeouts;

    int GetPort() const { return port; }
    bool GetPacketBlocking( netadr_t &from, void *data, int &size, int maxSize, int timeout ) {
        if ( blockingTimeouts.size() > 10000 ) {
            throw std::runtime_error( "runaway GetPacketBlocking poll loop" );
        }
        blockingTimeouts.push_back( timeout );
        if ( !packets.empty() && packets.front().arrivalMs <= simClockMs ) {
            from.type = NA_IP;
            static_cast<byte *>( data )[ 0 ] = packets.front().kind;
            size = ( maxSize > 0 ) ? 1 : 0;
            packets.pop_front();
            return true;
        }
        if ( timeout < 0 ) {
            size = 0;
            return false;
        }
        // timeout == 0 is the final 1 ms spin before the next tic while wall time ticks.
        const int waitMsec = ( timeout == 0 ) ? 1 : timeout;
        const int deadline = simClockMs + waitMsec;
        if ( !packets.empty() && packets.front().arrivalMs <= deadline ) {
            simClockMs = packets.front().arrivalMs;
            from.type = NA_IP;
            static_cast<byte *>( data )[ 0 ] = packets.front().kind;
            size = ( maxSize > 0 ) ? 1 : 0;
            packets.pop_front();
            return true;
        }
        simClockMs = deadline;
        size = 0;
        return false;
    }
};

struct TestGame {
    std::function<void()> onRunFrame;
    int runFrameCalls = 0;
    bool pureReady = false;
    void SetServerInfo( const idDict & ) {}
    void ThrottleUserInfo() {}
    allowReply_t ServerAllowClient( int numClients, int maxPlayers, bool siPure, std::string &reason ) const {
        reason.clear();
        if ( siPure && !pureReady ) {
            reason = "#str_07139";
            return ALLOW_NOTYET;
        }
        if ( maxPlayers <= 0 ) {
            reason = "#str_07140";
            return ALLOW_NOTYET;
        }
        if ( numClients >= maxPlayers ) {
            reason = "#str_07141";
            return ALLOW_NOTYET;
        }
        return ALLOW_YES;
    }
    gameReturn_t RunFrame( const usercmd_t * ) {
        ++runFrameCalls;
        pureReady = true;
        if ( onRunFrame ) {
            onRunFrame();
        }
        return {};
    }
};
static TestGame gameStore, *game = &gameStore;

static inline int AsyncServer_NextGameFrameMsec( int gameFrame ) {
    return common->GetUserCmdDeltaMsec( gameFrame + 1 );
}
static inline int AsyncServer_SnapshotFrameInterval() { return 3; }
static inline void AsyncServer_SendFragmentBurst( TestChannel &, TestPort &, int ) {}

/* @SERVER_CONST_AND_HELPERS@ */

struct idAsyncServer {
    bool active = true;
    int realTime = 0;
    int serverTime = 0;
    int localClientNum = -1;
    int gameFrame = 0;
    int gameTime = 0;
    int gameTimeResidual = 0;
    int nextAsyncStatsTime = 0;
    TestPort serverPort;
    serverClient_t clients[ MAX_ASYNC_CLIENTS ]{};
    usercmd_t userCmds[ MAX_USERCMD_BACKUP ][ MAX_ASYNC_CLIENTS ]{};

    std::vector<int> heartbeatTimes;
    std::vector<int> timeoutCheckTimes;
    std::vector<int> queryHandledTimes;
    std::vector<int> emptySendTimes;
    int rconSeenResidual = -1;
    int joinSeenServerTime = -1;
    int joinSeenResidual = -1;
    std::function<bool( byte )> onPacket;

    int UpdateTime( int clamp ) {
        const int time = Sys_Milliseconds();
        const int msec = idMath::ClampInt( 0, clamp, time - realTime );
        realTime = time;
        serverTime += msec;
        return msec;
    }
    int GetNumClients() const {
        int ret = 0;
        for ( int i = 0; i < MAX_ASYNC_CLIENTS; i++ ) {
            if ( clients[ i ].clientState >= SCS_CONNECTED ) {
                ret++;
            }
        }
        return ret;
    }
    int GetNumIdleClients() const { return 0; }
    int GetDelay() const { return gameTimeResidual; }
    int GetOutgoingRate() const { return 0; }
    int GetIncomingRate() const { return 0; }
    int GetClientOutgoingRate( int ) const { return -1; }
    int GetClientIncomingRate( int ) const { return -1; }
    float GetClientOutgoingCompression( int ) const { return 0.0f; }
    float GetClientIncomingCompression( int ) const { return 0.0f; }
    void ProcessConnectionLessMessages() {}
    void MasterHeartbeat() { heartbeatTimes.push_back( serverTime ); }
    void DropClient( int slot, const char * ) { clients[ slot ].clientState = SCS_ZOMBIE; }
    void CheckClientTimeouts() { timeoutCheckTimes.push_back( serverTime ); }
    void ExecuteMapChange() {
        gameFrame = 0;
        gameTime = 0;
        gameTimeResidual = 0;
        gameStore.pureReady = false;
    }
    void SendSyncedCvarsBroadcast( const idDict & ) {}
    void SendUserInfoBroadcast( int, const idDict & ) {}
    void LocalClientInput() {}
    void DuplicateUsercmds( int, int ) {}
    void CountLateUsercmds( int ) {}
    void SendPendingUserInfo( int, int ) {}
    void SendPingToClient( int ) {}
    bool SendSnapshotToClient( int ) { return true; }
    void SendEmptyToClient( int ) { emptySendTimes.push_back( serverTime ); }
    void FlushVoiceMessages() {}
    void UpdateAsyncStatsAvg() {}
    void GetAsyncStatsAvgMsg( idStr & ) {}
    bool ProcessMessage( const netadr_t &, idBitMsg &msg ) {
        const byte kind = ( msg.data != nullptr && msg.size > 0 ) ? msg.data[ 0 ] : 0;
        if ( onPacket ) {
            return onPacket( kind );
        }
        return false;
    }

    bool ShouldPauseEmptyDedicated( void ) const;
    void RunFrame( bool allowBlocking );
};

/* @SERVER_METHODS@ */
'''

SERVER_MAIN = r'''
static void check( bool ok, const char *message ) {
    if ( !ok ) {
        throw std::runtime_error( message );
    }
}

static void resetEnv( idAsyncServer &srv ) {
    simClockMs = 0;
    cvarStore = TestCVarSystem{};
    cvarStore.SetInt( "si_pure", 1 );
    cvarStore.SetInt( "bot_minPlayers", 0 );
    cvarStore.SetInt( "bot_withHumans", 0 );
    cvarStore.SetInt( "g_artificialPlayerCount", 0 );
    cvarStore.SetInt( "g_artificialPlayersActive", 0 );
    idAsyncNetwork::serverDedicated.intVal = 1;
    idAsyncNetwork::idleServer.intVal = 0;
    idAsyncNetwork::multiViewDemo.recording = false;
    gameStore = TestGame{};
    srv = idAsyncServer{};
}

static void resetInitializedEmpty( idAsyncServer &srv ) {
    resetEnv( srv );
    // Represent a map that has already completed its post-load frame (mpGame.Run()
    // set pureReady = true and transitioned out of INACTIVE).
    srv.gameFrame = 1;
    srv.gameTime = 16;
    gameStore.pureReady = true;
}

int main() {
    try {
        idAsyncServer srv;

        // 1. Empty dedicated server with bots off (past initial post-load frame):
        // pauses on 100 ms waits, advances serverTime and runs housekeeping, runs 0 game frames.
        resetInitializedEmpty( srv );
        for ( int pass = 0; pass < 50; ++pass ) {
            srv.RunFrame( true );
        }
        check( simClockMs == 5000 && srv.serverTime == 5000, "empty dedicated server clock did not advance 5000 ms" );
        check( gameStore.runFrameCalls == 0 && srv.gameFrame == 1 && srv.gameTime == 16 && srv.gameTimeResidual == 0,
               "empty dedicated server simulated game frames while idle" );
        check( srv.heartbeatTimes.size() == 50 && srv.timeoutCheckTimes.size() == 50,
               "empty dedicated server skipped housekeeping" );
        check( srv.serverPort.blockingTimeouts.size() == 50, "empty dedicated server woke more than once per 100 ms" );
        for ( int t : srv.serverPort.blockingTimeouts ) {
            check( t == DEDICATED_IDLE_PACKET_MSEC, "empty dedicated server did not wait for DEDICATED_IDLE_PACKET_MSEC" );
        }

        // 2. Fresh dedicated map with bot_minPlayers 2:
        // Prey's hhArtificialPlayer bots are game-side entities (GetNumClients() stays 0),
        // so the server must keep ticking on bot_minPlayers > 0 and while g_artificialPlayersActive > 0.
        resetEnv( srv );
        cvarStore.SetInt( "bot_minPlayers", 2 );
        int addBotAtMs = -1;
        int activeBots = 0;
        gameStore.onRunFrame = [&]() {
            const int desired = Max( cvarStore.GetCVarInteger( "bot_minPlayers" ),
                                     cvarStore.GetCVarInteger( "g_artificialPlayerCount" ) );
            if ( activeBots < desired ) {
                if ( addBotAtMs < 0 ) {
                    addBotAtMs = srv.serverTime;
                }
                ++activeBots;
                cvarStore.SetInt( "g_artificialPlayersActive", activeBots );
            } else if ( activeBots > desired ) {
                --activeBots;
                cvarStore.SetInt( "g_artificialPlayersActive", activeBots );
            }
        };
        while ( simClockMs < 100 && activeBots < 2 ) {
            srv.RunFrame( true );
            if ( srv.gameTimeResidual < AsyncServer_NextGameFrameMsec( srv.gameFrame ) ) {
                ++simClockMs;
            }
        }
        check( addBotAtMs >= 16 && addBotAtMs <= 20, "fresh dedicated map with bot_minPlayers 2 did not spawn first bot on first tic" );
        check( activeBots == 2 && srv.GetNumClients() == 0 && !srv.ShouldPauseEmptyDedicated(),
               "active Prey artificial players did not keep dedicated server ticking" );

        // 3. Lowering bot_minPlayers back to 0 on a bot-populated server with 0 humans:
        // g_artificialPlayersActive keeps the server ticking until ReconcileArtificialPlayers()
        // removes every bot, then the server cleanly returns to 100 ms idle waits.
        cvarStore.SetInt( "bot_minPlayers", 0 );
        check( !srv.ShouldPauseEmptyDedicated(), "server paused before active bots were reconciled out" );
        while ( simClockMs < 200 && activeBots > 0 ) {
            srv.RunFrame( true );
            if ( srv.gameTimeResidual < AsyncServer_NextGameFrameMsec( srv.gameFrame ) ) {
                ++simClockMs;
            }
        }
        check( activeBots == 0 && cvarStore.GetCVarInteger( "g_artificialPlayersActive" ) == 0,
               "lowering bot_minPlayers to 0 did not despawn active bots" );
        check( srv.ShouldPauseEmptyDedicated(), "server did not resume idle pause after bots were removed" );
        const int framesBeforePause = gameStore.runFrameCalls;
        srv.serverPort.blockingTimeouts.clear();
        for ( int pass = 0; pass < 5; ++pass ) {
            srv.RunFrame( true );
        }
        check( gameStore.runFrameCalls == framesBeforePause && srv.serverPort.blockingTimeouts.size() == 5,
               "server did not stay paused after bots were removed" );

        // 4. Fresh dedicated map with g_artificialPlayerCount 2 (bot_minPlayers 0):
        // must tick and spawn bots, then enabling g_artificialPlayerCount on an already-empty
        // server must also wake and spawn bots.
        resetInitializedEmpty( srv );
        for ( int pass = 0; pass < 10; ++pass ) {
            srv.RunFrame( true );
        }
        check( simClockMs == 1000 && gameStore.runFrameCalls == 0, "baseline empty server did not pause" );
        cvarStore.SetInt( "g_artificialPlayerCount", 2 );
        addBotAtMs = -1;
        activeBots = 0;
        gameStore.onRunFrame = [&]() {
            if ( activeBots < cvarStore.GetCVarInteger( "g_artificialPlayerCount" ) ) {
                if ( addBotAtMs < 0 ) {
                    addBotAtMs = srv.serverTime;
                }
                ++activeBots;
                cvarStore.SetInt( "g_artificialPlayersActive", activeBots );
            }
        };
        while ( simClockMs < 1100 && addBotAtMs < 0 ) {
            srv.RunFrame( true );
            if ( srv.gameTimeResidual < AsyncServer_NextGameFrameMsec( srv.gameFrame ) ) {
                ++simClockMs;
            }
        }
        check( addBotAtMs >= 1016 && addBotAtMs <= 1020 && activeBots == 1,
               "enabling g_artificialPlayerCount on an already-empty server did not trigger bot spawn" );

        // 5. RCON enables bot_minPlayers 2 at +80 ms into an idle wait:
        // idle wait is discarded (no 5-frame burst), then the next pass runs 1 frame and spawns a bot.
        resetInitializedEmpty( srv );
        for ( int pass = 0; pass < 5; ++pass ) {
            srv.RunFrame( true );
        }
        check( simClockMs == 500 && gameStore.runFrameCalls == 0, "pre-rcon idle wait ran frames" );
        srv.serverPort.packets.push_back( { 580, 'R' } );
        srv.onPacket = [&]( byte kind ) -> bool {
            if ( kind == 'R' ) {
                srv.rconSeenResidual = srv.gameTimeResidual;
                cvarStore.SetInt( "bot_minPlayers", 2 );
                return true;
            }
            return false;
        };
        srv.RunFrame( true );
        check( simClockMs == 580 && srv.rconSeenResidual == 0 && srv.gameTimeResidual == 0 && gameStore.runFrameCalls == 0,
               "RCON waking an empty wait leaked idle residual" );
        addBotAtMs = -1;
        gameStore.onRunFrame = [&]() {
            if ( addBotAtMs < 0 ) {
                addBotAtMs = srv.serverTime;
                cvarStore.SetInt( "g_artificialPlayersActive", 1 );
            }
        };
        while ( simClockMs < 650 && addBotAtMs < 0 ) {
            srv.RunFrame( true );
            if ( srv.gameTimeResidual < AsyncServer_NextGameFrameMsec( srv.gameFrame ) ) {
                ++simClockMs;
            }
        }
        check( addBotAtMs >= 596 && addBotAtMs <= 600 && gameStore.runFrameCalls == 1,
               "enabling bot_minPlayers via RCON did not run a single clean frame" );

        // 5b. bot_withHumans 1: Minimum Players must not keep an empty dedicated
        // server ticking once past its post-load frame. RCON can still set
        // bot_minPlayers, but with no humans the fill target stays zero and the
        // idle pause continues.
        resetInitializedEmpty( srv );
        cvarStore.SetInt( "bot_withHumans", 1 );
        for ( int pass = 0; pass < 5; ++pass ) {
            srv.RunFrame( true );
        }
        check( simClockMs == 500 && gameStore.runFrameCalls == 0, "pre-rcon idle wait with bot_withHumans ran frames" );
        srv.serverPort.packets.push_back( { 580, 'R' } );
        srv.onPacket = [&]( byte kind ) -> bool {
            if ( kind == 'R' ) {
                srv.rconSeenResidual = srv.gameTimeResidual;
                cvarStore.SetInt( "bot_minPlayers", 2 );
                return true;
            }
            return false;
        };
        srv.RunFrame( true );
        check( simClockMs == 580 && srv.rconSeenResidual == 0 && srv.gameTimeResidual == 0 && gameStore.runFrameCalls == 0,
               "RCON waking an empty wait with bot_withHumans leaked idle residual" );
        check( srv.ShouldPauseEmptyDedicated(), "bot_withHumans left Minimum Players ticking an empty server" );
        srv.serverPort.blockingTimeouts.clear();
        for ( int pass = 0; pass < 5; ++pass ) {
            srv.RunFrame( true );
        }
        check( gameStore.runFrameCalls == 0 && srv.serverPort.blockingTimeouts.size() == 5,
               "bot_withHumans did not keep the empty dedicated server paused after Minimum Players was set" );

        // 5c. Last human leaves with bot_withHumans 1 and Minimum Players 2:
        // remaining bots keep the server ticking until they are reconciled out,
        // then the empty dedicated server returns to 100 ms idle waits.
        resetInitializedEmpty( srv );
        cvarStore.SetInt( "bot_withHumans", 1 );
        cvarStore.SetInt( "bot_minPlayers", 2 );
        srv.clients[ 0 ].clientState = SCS_INGAME;
        activeBots = 1;
        cvarStore.SetInt( "g_artificialPlayersActive", 1 );
        gameStore.onRunFrame = [&]() {
            const int humans = srv.GetNumClients();
            const int desired = ( humans > 0 )
                ? Max( 0, cvarStore.GetCVarInteger( "bot_minPlayers" ) - humans )
                : 0;
            if ( activeBots < desired ) {
                ++activeBots;
                cvarStore.SetInt( "g_artificialPlayersActive", activeBots );
            } else if ( activeBots > desired ) {
                --activeBots;
                cvarStore.SetInt( "g_artificialPlayersActive", activeBots );
            }
        };
        srv.serverPort.packets.push_back( { 5, 'D' } );
        srv.onPacket = [&]( byte kind ) -> bool {
            if ( kind == 'D' ) {
                srv.clients[ 0 ].clientState = SCS_ZOMBIE;
            }
            return false;
        };
        srv.RunFrame( true );
        if ( activeBots > 0 ) {
            check( !srv.ShouldPauseEmptyDedicated(), "server paused before remaining bots were reconciled out" );
        }
        while ( simClockMs < 80 && activeBots > 0 ) {
            srv.RunFrame( true );
            if ( srv.gameTimeResidual < AsyncServer_NextGameFrameMsec( srv.gameFrame ) ) {
                ++simClockMs;
            }
        }
        check( activeBots == 0 && cvarStore.GetCVarInteger( "g_artificialPlayersActive" ) == 0,
               "bot_withHumans did not despawn Minimum Players bots after the last human left" );
        check( srv.ShouldPauseEmptyDedicated(), "server did not resume idle pause after bot_withHumans cleared the empty roster" );
        const int framesAfterHumansLeft = gameStore.runFrameCalls;
        srv.serverPort.blockingTimeouts.clear();
        for ( int pass = 0; pass < 5; ++pass ) {
            srv.RunFrame( true );
        }
        check( gameStore.runFrameCalls == framesAfterHumansLeft && srv.serverPort.blockingTimeouts.size() == 5,
               "server did not stay paused after bot_withHumans removed the last bots" );

        // 6. 40 OOB queries spaced 50 ms apart followed by a client join at 2050 ms:
        // housekeeping must keep running every <= 100 ms throughout the query stream,
        // 0 game frames during queries, and the join pass runs 1 frame (not 123).
        resetInitializedEmpty( srv );
        for ( int q = 1; q <= 40; ++q ) {
            srv.serverPort.packets.push_back( { q * 50, 'Q' } );
        }
        srv.serverPort.packets.push_back( { 2050, 'J' } );
        int framesDuringQueries = 0;
        int joinPassFrames = 0;
        bool joined = false;
        srv.onPacket = [&]( byte kind ) -> bool {
            if ( kind == 'Q' ) {
                srv.queryHandledTimes.push_back( srv.serverTime );
                return false;
            }
            if ( kind == 'J' ) {
                srv.joinSeenServerTime = srv.serverTime;
                srv.joinSeenResidual = srv.gameTimeResidual;
                srv.clients[ 0 ].clientState = SCS_CONNECTED;
                joined = true;
                return false;
            }
            return false;
        };
        while ( !joined ) {
            const int before = gameStore.runFrameCalls;
            srv.RunFrame( true );
            if ( !joined ) {
                framesDuringQueries += ( gameStore.runFrameCalls - before );
            } else {
                joinPassFrames = gameStore.runFrameCalls - before;
            }
        }
        check( srv.queryHandledTimes.size() == 40, "not all 40 queries were answered" );
        for ( int q = 0; q < 40; ++q ) {
            check( srv.queryHandledTimes[ q ] == ( q + 1 ) * 50, "query was not answered immediately on arrival" );
        }
        check( framesDuringQueries == 0, "queries on an empty server triggered game simulation" );
        int heartbeatsBeforeJoin = 0;
        int timeoutsBeforeJoin = 0;
        int prevHb = 0;
        for ( int t : srv.heartbeatTimes ) {
            if ( t <= 2000 ) {
                check( t - prevHb <= DEDICATED_IDLE_PACKET_MSEC, "MasterHeartbeat was deferred past 100 ms under continuous queries" );
                prevHb = t;
                ++heartbeatsBeforeJoin;
            }
        }
        int prevTo = 0;
        for ( int t : srv.timeoutCheckTimes ) {
            if ( t <= 2000 ) {
                check( t - prevTo <= DEDICATED_IDLE_PACKET_MSEC, "CheckClientTimeouts was deferred past 100 ms under continuous queries" );
                prevTo = t;
                ++timeoutsBeforeJoin;
            }
        }
        check( heartbeatsBeforeJoin >= 20 && timeoutsBeforeJoin >= 20,
               "housekeeping did not run regularly across 40 queries spaced 50 ms apart" );
        check( srv.joinSeenServerTime == 2050 && srv.joinSeenResidual == 0,
               "join after query stream did not see updated serverTime with discarded idle residual" );
        check( joinPassFrames == 1, "join after 2000 ms of queries fast-forwarded multiple game frames" );

        // 7. Join 90 ms into a 100 ms empty wait:
        // idle wait must be discarded before ProcessMessage moves client to SCS_CONNECTED,
        // running 1 game frame (not 5).
        resetInitializedEmpty( srv );
        srv.serverPort.packets.push_back( { 90, 'J' } );
        srv.onPacket = [&]( byte kind ) -> bool {
            if ( kind == 'J' ) {
                srv.joinSeenServerTime = srv.serverTime;
                srv.joinSeenResidual = srv.gameTimeResidual;
                srv.clients[ 0 ].clientState = SCS_CONNECTED;
            }
            return false;
        };
        srv.RunFrame( true );
        check( srv.joinSeenServerTime == 90 && srv.joinSeenResidual == 0,
               "join 90 ms into empty wait did not discard idle time before ProcessMessage" );
        check( gameStore.runFrameCalls == 1, "join 90 ms into empty wait ran catch-up game frames" );

        // 8. Last client disconnects mid-pass:
        // exits immediately for housekeeping and final sends without sleeping 100 ms,
        // runs 0 empty game frames, then idles on 100 ms waits while SCS_ZOMBIE expires.
        resetInitializedEmpty( srv );
        srv.clients[ 0 ].clientState = SCS_INGAME;
        srv.serverPort.packets.push_back( { 5, 'D' } );
        srv.onPacket = [&]( byte kind ) -> bool {
            if ( kind == 'D' ) {
                srv.clients[ 0 ].clientState = SCS_ZOMBIE;
            }
            return false;
        };
        srv.RunFrame( true );
        check( simClockMs == 5 && srv.heartbeatTimes.size() == 1 && srv.heartbeatTimes[ 0 ] == 5,
               "disconnect pass stalled before running housekeeping" );
        check( srv.emptySendTimes.size() == 1 && srv.emptySendTimes[ 0 ] == 5,
               "disconnect pass did not flush final sends for zombie slot" );
        check( gameStore.runFrameCalls == 0 && srv.gameTimeResidual == 0,
               "disconnect pass simulated empty game frames" );
        srv.serverPort.blockingTimeouts.clear();
        srv.RunFrame( true );
        check( simClockMs == 105 && srv.serverPort.blockingTimeouts.size() == 1 &&
               srv.serverPort.blockingTimeouts[ 0 ] == DEDICATED_IDLE_PACKET_MSEC && gameStore.runFrameCalls == 0,
               "post-disconnect pass with zombie client did not enter idle wait" );

        // 9. Guardrails that keep an empty server ticking:
        // gameFrame == 0 (post-load pureReady init), SCS_PUREWAIT, bot_minPlayers,
        // g_artificialPlayerCount, g_artificialPlayersActive, MVD recording, and listen server.
        resetEnv( srv );
        check( !srv.ShouldPauseEmptyDedicated(), "fresh map (gameFrame == 0) must run an initial frame before pausing" );
        srv.gameFrame = 1;
        check( srv.ShouldPauseEmptyDedicated(), "baseline empty dedicated server should pause once initialized" );
        srv.clients[ 0 ].clientState = SCS_PUREWAIT;
        check( !srv.ShouldPauseEmptyDedicated(), "SCS_PUREWAIT client must not pause server" );
        srv.clients[ 0 ].clientState = SCS_FREE;
        cvarStore.SetInt( "bot_minPlayers", 1 );
        check( !srv.ShouldPauseEmptyDedicated(), "bot_minPlayers > 0 must not pause server" );
        cvarStore.SetInt( "bot_withHumans", 1 );
        check( srv.ShouldPauseEmptyDedicated(), "bot_withHumans must allow pause when Minimum Players has no humans or bots" );
        cvarStore.SetInt( "g_artificialPlayersActive", 1 );
        check( !srv.ShouldPauseEmptyDedicated(), "active artificial players must not pause server" );
        cvarStore.SetInt( "g_artificialPlayersActive", 0 );
        cvarStore.SetInt( "g_artificialPlayerCount", 1 );
        check( !srv.ShouldPauseEmptyDedicated(), "g_artificialPlayerCount > 0 must not pause server" );
        cvarStore.SetInt( "g_artificialPlayerCount", 0 );
        cvarStore.SetInt( "bot_withHumans", 0 );
        cvarStore.SetInt( "bot_minPlayers", 0 );
        cvarStore.SetInt( "g_artificialPlayerCount", 1 );
        check( !srv.ShouldPauseEmptyDedicated(), "g_artificialPlayerCount > 0 must not pause server" );
        cvarStore.SetInt( "g_artificialPlayerCount", 0 );
        cvarStore.SetInt( "g_artificialPlayersActive", 1 );
        check( !srv.ShouldPauseEmptyDedicated(), "active artificial players must not pause server" );
        cvarStore.SetInt( "g_artificialPlayersActive", 0 );
        idAsyncNetwork::multiViewDemo.recording = true;
        check( !srv.ShouldPauseEmptyDedicated(), "active MVD recording must not pause server" );
        idAsyncNetwork::multiViewDemo.recording = false;
        idAsyncNetwork::serverDedicated.intVal = 0;
        check( !srv.ShouldPauseEmptyDedicated(), "listen server must never use empty dedicated pause" );

        // 10. Pure empty dedicated server with bot_minPlayers 4 and bot_withHumans 1:
        // must run its initial post-map-load game frame so mpGame.Run() sets pureReady,
        // then enter idle pause, and allow a client to connect instead of deadlocking
        // forever on ALLOW_NOTYET (#str_07139).
        resetEnv( srv );
        cvarStore.SetInt( "si_pure", 1 );
        cvarStore.SetInt( "bot_minPlayers", 4 );
        cvarStore.SetInt( "bot_withHumans", 1 );
        check( !gameStore.pureReady && !srv.ShouldPauseEmptyDedicated(),
               "fresh pure dedicated server with bot_withHumans paused before initial frame" );
        int earlyDenies = 0;
        int allowedConnects = 0;
        std::string denyReason;
        srv.serverPort.packets.push_back( { 5, 'C' } );
        srv.onPacket = [&]( byte kind ) -> bool {
            if ( kind == 'C' ) {
                std::string reason;
                const allowReply_t reply = gameStore.ServerAllowClient(
                    srv.GetNumClients(), 8, cvarStore.GetCVarBool( "si_pure" ), reason );
                if ( reply != ALLOW_YES ) {
                    ++earlyDenies;
                    denyReason = reason;
                    return false;
                }
                ++allowedConnects;
                srv.joinSeenServerTime = srv.serverTime;
                srv.joinSeenResidual = srv.gameTimeResidual;
                srv.clients[ 0 ].clientState = SCS_CONNECTED;
            }
            return false;
        };
        srv.RunFrame( true );
        check( earlyDenies == 1 && denyReason == "#str_07139",
               "premature connect before frame 0 should still enforce pureReady check" );
        check( gameStore.pureReady && srv.gameFrame == 1 && gameStore.runFrameCalls == 1 && srv.gameTimeResidual == 0,
               "pure empty dedicated server with bot_withHumans did not reach pureReady on frame 0" );
        check( cvarStore.GetCVarInteger( "g_artificialPlayersActive" ) == 0 && srv.ShouldPauseEmptyDedicated(),
               "pure empty dedicated server with bot_withHumans did not pause after reaching pureReady" );
        srv.serverPort.blockingTimeouts.clear();
        for ( int pass = 0; pass < 10; ++pass ) {
            srv.RunFrame( true );
        }
        check( gameStore.runFrameCalls == 1 && srv.gameFrame == 1 && srv.serverPort.blockingTimeouts.size() == 10,
               "pure empty dedicated server with bot_withHumans failed to stay paused once pure-ready" );
        for ( int t : srv.serverPort.blockingTimeouts ) {
            check( t == DEDICATED_IDLE_PACKET_MSEC,
                   "pure-ready idle wait with bot_withHumans did not block for DEDICATED_IDLE_PACKET_MSEC" );
        }
        const int retryConnectAt = simClockMs + 50;
        srv.serverPort.packets.push_back( { retryConnectAt, 'C' } );
        srv.RunFrame( true );
        check( allowedConnects == 1 && srv.clients[ 0 ].clientState == SCS_CONNECTED,
               "client connecting to paused pure-ready server (bot_withHumans 1) was refused" );
        check( srv.joinSeenServerTime == retryConnectAt && srv.joinSeenResidual == 0 && gameStore.runFrameCalls == 2,
               "connecting to paused pure-ready server (bot_withHumans 1) did not wake cleanly with 1 frame" );

        // 11. Pure empty dedicated server with bot_minPlayers 0 (default):
        // must reach pureReady on exactly 1 post-load frame even if map-load teardown
        // leaves a large initial clock delta, then pause and accept connects cleanly.
        resetEnv( srv );
        cvarStore.SetInt( "si_pure", 1 );
        cvarStore.SetInt( "bot_minPlayers", 0 );
        cvarStore.SetInt( "bot_withHumans", 0 );
        simClockMs = 80; // simulate 80 ms elapsed between map load end and first RunFrame
        srv.RunFrame( true );
        check( gameStore.pureReady && srv.gameFrame == 1 && gameStore.runFrameCalls == 1 && srv.gameTimeResidual == 0,
               "pure empty dedicated server (bot_minPlayers 0) did not run exactly 1 init frame to reach pureReady" );
        check( srv.ShouldPauseEmptyDedicated(),
               "pure empty dedicated server (bot_minPlayers 0) did not pause once pure-ready" );
        srv.serverPort.blockingTimeouts.clear();
        for ( int pass = 0; pass < 10; ++pass ) {
            srv.RunFrame( true );
        }
        check( gameStore.runFrameCalls == 1 && srv.gameFrame == 1 && srv.serverPort.blockingTimeouts.size() == 10,
               "pure empty dedicated server (bot_minPlayers 0) did not stay paused while empty" );
        for ( int t : srv.serverPort.blockingTimeouts ) {
            check( t == DEDICATED_IDLE_PACKET_MSEC,
                   "pure-ready idle wait (bot_minPlayers 0) did not block for DEDICATED_IDLE_PACKET_MSEC" );
        }
        allowedConnects = 0;
        const int stockConnectAt = simClockMs + 40;
        srv.serverPort.packets.push_back( { stockConnectAt, 'C' } );
        srv.onPacket = [&]( byte kind ) -> bool {
            if ( kind == 'C' ) {
                std::string reason;
                const allowReply_t reply = gameStore.ServerAllowClient(
                    srv.GetNumClients(), 8, cvarStore.GetCVarBool( "si_pure" ), reason );
                check( reply == ALLOW_YES, "pure-ready server (bot_minPlayers 0) rejected client with ALLOW_NOTYET" );
                ++allowedConnects;
                srv.clients[ 0 ].clientState = SCS_CONNECTED;
            }
            return false;
        };
        srv.RunFrame( true );
        check( allowedConnects == 1 && srv.clients[ 0 ].clientState == SCS_CONNECTED && gameStore.runFrameCalls == 2,
               "client could not join paused pure-ready server (bot_minPlayers 0)" );

        // 12. Pure empty dedicated map change (both bot_withHumans 1 and bot_minPlayers 0):
        // ExecuteMapChange resets gameFrame = 0 and mpGame.Reset() resets pureReady = false;
        // the server must run 1 frame on the new map to restore pureReady, pause again,
        // and accept connecting clients on the new map.
        for ( int mode = 0; mode < 2; ++mode ) {
            resetInitializedEmpty( srv );
            cvarStore.SetInt( "si_pure", 1 );
            if ( mode == 0 ) {
                cvarStore.SetInt( "bot_minPlayers", 4 );
                cvarStore.SetInt( "bot_withHumans", 1 );
            } else {
                cvarStore.SetInt( "bot_minPlayers", 0 );
                cvarStore.SetInt( "bot_withHumans", 0 );
            }
            srv.gameFrame = 500;
            srv.gameTime = 500 * 16;
            check( srv.ShouldPauseEmptyDedicated() && gameStore.pureReady,
                   "pre-map-change server should be pure-ready and paused" );

            srv.ExecuteMapChange();
            check( !gameStore.pureReady && srv.gameFrame == 0 && !srv.ShouldPauseEmptyDedicated(),
                   "map change did not unpause empty dedicated server until pureReady is restored" );
            srv.RunFrame( true );
            check( gameStore.pureReady && srv.gameFrame == 1 && gameStore.runFrameCalls == 1 && srv.gameTimeResidual == 0,
                   "post-map-change empty server did not restore pureReady in 1 game frame" );
            check( srv.ShouldPauseEmptyDedicated(),
                   "post-map-change empty server did not resume pause after pureReady" );
            srv.serverPort.blockingTimeouts.clear();
            for ( int pass = 0; pass < 5; ++pass ) {
                srv.RunFrame( true );
            }
            check( gameStore.runFrameCalls == 1 && srv.serverPort.blockingTimeouts.size() == 5,
                   "post-map-change empty server did not stay paused" );
            allowedConnects = 0;
            srv.serverPort.packets.push_back( { simClockMs + 30, 'C' } );
            srv.onPacket = [&]( byte kind ) -> bool {
                if ( kind == 'C' ) {
                    std::string reason;
                    const allowReply_t reply = gameStore.ServerAllowClient(
                        srv.GetNumClients(), 8, cvarStore.GetCVarBool( "si_pure" ), reason );
                    check( reply == ALLOW_YES, "post-map-change pure server rejected client" );
                    ++allowedConnects;
                    srv.clients[ 0 ].clientState = SCS_CONNECTED;
                }
                return false;
            };
            srv.RunFrame( true );
            check( allowedConnects == 1 && srv.clients[ 0 ].clientState == SCS_CONNECTED && gameStore.runFrameCalls == 2,
                   "client could not join pure server after empty map change" );
        }

        std::puts( "dedicated empty idle server loop: PASS" );
        return 0;
    } catch ( const std::exception &e ) {
        std::fprintf( stderr, "FAIL: %s\n", e.what() );
        return 1;
    }
}
'''


TIMER_SUPPORT = r'''
#include <atomic>
#include <climits>
#include <cmath>
#include <cstdio>
#include <limits>
#include <stdexcept>
#include <vector>

static void require( bool ok, const char *message ) {
    if ( !ok ) {
        throw std::runtime_error( message );
    }
}

static int simNow = 0;
static int com_ticNumber = 0;
static int events = 0;
static bool com_shuttingDown = false;
static bool lastTicMsecValid = false;
static bool smoothSlow = false;
static bool stopRequested = false;
static int stopAtNow = 0;
static double lastTicMsec = 0.0;
static std::vector<unsigned> recordedSleeps;

static int Sys_Milliseconds() { return simNow; }
struct Cvar {
    float value = 1.0f;
    bool GetBool() const { return value != 0.0f; }
    float GetFloat() const { return value; }
};
static Cvar com_preciseTic{ 1.0f };
static Cvar com_timescale{ 1.0f };
static std::atomic<float> openQ4_gameTimeScale{ 1.0f };
static bool openQ4_ShouldUseSmoothSingleplayerSlowTime( float ) { return smoothSlow; }

struct idCommonLocal {
    void Async();
    void SingleAsyncTic() { ++com_ticNumber; }
    int GetUserCmdMsecNumerator() const { return 1000; }
    int GetUserCmdMsecDenominator() const { return 60; }
    /* @USERCMD_INTERVAL@ */
};
static idCommonLocal commonValue;
static idCommonLocal *common = &commonValue;

static constexpr int TRIGGER_EVENT_ONE = 1;
static void Sys_TriggerEvent( int event ) {
    require( event == TRIGGER_EVENT_ONE, "wrong trigger event" );
    ++events;
}
static bool Sys_IsCurrentThreadStopRequested() {
    return stopRequested || ( stopAtNow > 0 && simNow >= stopAtNow );
}
static int TestUsleep( unsigned usec ) {
    require( usec >= 1000u && usec <= 50000u, "async thread sleep out of [1ms, 50ms] bounds" );
    recordedSleeps.push_back( usec );
    simNow += static_cast<int>( usec / 1000u );
    return 0;
}
#define usleep TestUsleep

/* @TIMER_FUNCTIONS@ */
'''

TIMER_MAIN = r'''
static void resetTimer( float scale = 1.0f, bool smooth = false ) {
    simNow = 0;
    com_ticNumber = 0;
    events = 0;
    com_shuttingDown = false;
    lastTicMsecValid = false;
    smoothSlow = smooth;
    stopRequested = false;
    stopAtNow = 0;
    lastTicMsec = 0.0;
    com_preciseTic.value = 1.0f;
    com_timescale.value = scale;
    openQ4_gameTimeScale.store( 1.0f );
    recordedSleeps.clear();
}

int main() {
    try {
        // 1. Linux Sys_AsyncThread over 1000 ms at 60 Hz hits 60 tics with far fewer than 1000 wakes.
        resetTimer();
        stopAtNow = 1000;
        Sys_AsyncThread();
        require( com_ticNumber >= 59 && com_ticNumber <= 61, "60 Hz async thread drifted off cadence" );
        require( events == com_ticNumber, "wake event count did not match tic count" );
        require( recordedSleeps.size() < 250, "async thread is still polling every millisecond" );

        // 2. com_preciseTic 0 retains the historical 1 ms poll (one tic per wake).
        resetTimer();
        com_preciseTic.value = 0.0f;
        stopAtNow = 20;
        Sys_AsyncThread();
        // The 20th sleep reaches stopAtNow and triggers the post-sleep stop check before Async().
        require( recordedSleeps.size() == 20 && com_ticNumber == 19, "com_preciseTic 0 did not keep 1 ms poll" );
        for ( unsigned us : recordedSleeps ) {
            require( us == 1000u, "com_preciseTic 0 slept longer than 1 ms" );
        }

        // 3. Wrap boundary (Clang UBSan float-cast-overflow regression) and resumption.
        resetTimer();
        lastTicMsecValid = true;
        lastTicMsec = static_cast<double>( INT_MAX - 5 );
        simNow = INT_MIN;
        require( openQ4_GetAsyncThreadSleepMsec() == 1, "wrap boundary did not return 1 ms" );
        common->Async();
        require( com_ticNumber >= 1, "Async() did not recover at wrap boundary" );
        require( openQ4_GetAsyncThreadSleepMsec() == 15, "60 Hz sleep did not resume after wrap" );

        // 4. Slow timescale cap applied in floating point before int cast (extreme slow & degenerate).
        resetTimer( 1e-30f, false );
        lastTicMsecValid = true;
        lastTicMsec = 1000.0;
        simNow = 1000;
        require( openQ4_GetAsyncThreadSleepMsec() == 50, "extreme slow timescale was not capped before int cast" );
        for ( float bad : { 0.0f, -1.0f, std::numeric_limits<float>::quiet_NaN(), std::numeric_limits<float>::infinity() } ) {
            resetTimer( bad, false );
            lastTicMsecValid = true;
            lastTicMsec = 1000.0;
            simNow = 1000;
            const int s = openQ4_GetAsyncThreadSleepMsec();
            require( s >= 1 && s <= 50, "degenerate timescale produced out-of-range sleep" );
        }

        std::puts( "posix async thread sleep pacing: PASS" );
        return 0;
    } catch ( const std::exception &e ) {
        std::fprintf( stderr, "FAIL: %s\n", e.what() );
        return 1;
    }
}
'''


GAME_RECONCILE_SUPPORT = r'''
#include <algorithm>
#include <cctype>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <stdexcept>
#include <string>
#include <unordered_map>
#include <vector>

using byte = unsigned char;

constexpr int MAX_CLIENTS = 32;
constexpr int MAX_GENTITIES = 64;
constexpr int MAX_GAME_MESSAGE_SIZE = 256;
constexpr int GENTITYNUM_BITS_PLUSCENT = 13;
constexpr int BOT_SKILL_LEVELS = 5;
constexpr int GAME_RELIABLE_MESSAGE_DELETE_ENT = 1;
constexpr int GAME_RELIABLE_MESSAGE_INIT_DECL_REMAP = 2;
constexpr int GAME_RELIABLE_MESSAGE_SPAWN_PLAYER = 3;

enum botRemovePreference_t {
    BOT_REMOVE_ANY = 0,
    BOT_REMOVE_PREFER_AUTOFILL,
    BOT_REMOVE_PREFER_MANUAL
};

template <typename T>
T Min( T a, T b ) { return a < b ? a : b; }
template <typename T>
T Max( T a, T b ) { return a > b ? a : b; }

namespace idMath {
inline int ClampInt( int min, int max, int value ) {
    if ( value < min ) return min;
    if ( value > max ) return max;
    return value;
}
}

struct idStr {
    std::string value;
    idStr() = default;
    idStr( const char *s ) : value( s ? s : "" ) {}
    const char *c_str() const { return value.c_str(); }
    static int Icmp( const char *a, const char *b ) {
        if ( !a ) a = "";
        if ( !b ) b = "";
        while ( *a && *b ) {
            const int ca = std::tolower( static_cast<unsigned char>( *a ) );
            const int cb = std::tolower( static_cast<unsigned char>( *b ) );
            if ( ca != cb ) return ca - cb;
            ++a;
            ++b;
        }
        return std::tolower( static_cast<unsigned char>( *a ) ) -
               std::tolower( static_cast<unsigned char>( *b ) );
    }
};

struct idDict {
    std::unordered_map<std::string, std::string> kv;
    void Clear() { kv.clear(); }
    void Set( const char *k, const char *v ) { kv[ k ] = v ? v : ""; }
    void SetInt( const char *k, int v ) { kv[ k ] = std::to_string( v ); }
    int GetInt( const char *k, const char *def = "0" ) const {
        auto it = kv.find( k );
        return std::atoi( it == kv.end() ? def : it->second.c_str() );
    }
    const char *GetString( const char *k, const char *def = "" ) const {
        auto it = kv.find( k );
        return it == kv.end() ? def : it->second.c_str();
    }
};

struct idBitMsg {
    void Init( byte *, int ) {}
    void BeginWriting() {}
    void WriteByte( int ) {}
    void WriteLong( int ) {}
    void WriteBits( int, int ) {}
};

struct idMsgQueue {
    void Init( int ) {}
};

struct TestCVar {
    int intVal = 0;
    int GetInteger() const { return intVal; }
    bool GetBool() const { return intVal != 0; }
    void SetInteger( int v ) { intVal = v; }
};

struct TestCVarSystem {
    std::unordered_map<std::string, int> ints;
    void SetInt( const char *name, int v ) { ints[ name ] = v; }
    int GetCVarInteger( const char *name ) const {
        auto it = ints.find( name );
        return it == ints.end() ? 0 : it->second;
    }
};

static TestCVarSystem cvarStore, *cvarSystem = &cvarStore;

struct TestCommon {
    void DPrintf( const char *, ... ) {}
};
static TestCommon commonStore, *common = &commonStore;

struct TestNetworkSystem {
    std::string clientAddresses[ MAX_CLIENTS ];
    const char *GetClientAddress( int clientNum ) {
        if ( clientNum < 0 || clientNum >= MAX_CLIENTS ) {
            return "";
        }
        return clientAddresses[ clientNum ].c_str();
    }
    void ServerSendReliableMessage( int, const idBitMsg & ) {}
    void ServerSendReliableMessageExcluding( int, const idBitMsg & ) {}
};
static TestNetworkSystem networkStore, *networkSystem = &networkStore;

struct TestMpGame {
    void ServerClientConnect( int ) {}
    void EnterGame( int ) {}
    void DisconnectClient( int ) {}
};

struct TestEntityStateAllocator {
    void Free( void * ) {}
};

struct idTypeInfo { int id; };
struct idEntity;
struct idGameLocal;
extern idGameLocal gameLocal;

struct idEntity {
    int entityNumber = -1;
    virtual ~idEntity();
    virtual bool IsType( const idTypeInfo &t ) const = 0;
};

struct hhPlayer : idEntity {
    static const idTypeInfo Type;
    bool IsType( const idTypeInfo &t ) const override { return t.id == Type.id; }
};
const idTypeInfo hhPlayer::Type{ 1 };

struct idCmdArgs {
    std::vector<std::string> args;
    idCmdArgs( std::initializer_list<const char *> init ) {
        for ( const char *s : init ) {
            args.emplace_back( s ? s : "" );
        }
    }
    int Argc() const { return static_cast<int>( args.size() ); }
    const char *Argv( int i ) const {
        return ( i >= 0 && i < Argc() ) ? args[ i ].c_str() : "";
    }
};

struct hhArtificialPlayer : hhPlayer {
    static const idTypeInfo Type;
    std::string botName;
    bool botAutoFilled = false;
    bool IsType( const idTypeInfo &t ) const override {
        return t.id == Type.id || t.id == hhPlayer::Type.id;
    }
    const char *GetBotCharacterName() const { return botName.c_str(); }
    bool IsBotAutoFilled() const { return botAutoFilled; }
    void SetBotAutoFilled( bool autoFilled ) { botAutoFilled = autoFilled; }
    void SayBotFarewell() {}
};
const idTypeInfo hhArtificialPlayer::Type{ 2 };

static TestCVar g_artificialPlayerCount{ 0 };
static TestCVar g_artificialPlayersActive{ 0 };
static TestCVar bot_minPlayers{ 0 };
static TestCVar bot_withHumans{ 0 };
static TestCVar bot_skill{ 3 };

/* @GAME_HELPERS@ */

struct idGameLocal {
    idDict serverInfo;
    int numClients = 0;
    idDict userInfo[ MAX_CLIENTS ];
    bool clientConnectionPending[ MAX_CLIENTS ]{};
    int lastServerRunId = -1;
    idEntity *entities[ MAX_GENTITIES ]{};
    int spawnIds[ MAX_GENTITIES ]{};
    void *clientEntityStates[ MAX_CLIENTS ][ MAX_GENTITIES ]{};
    int clientPVS[ MAX_CLIENTS ][ 4 ]{};
    idMsgQueue unreliableSnapMsg[ MAX_CLIENTS ];
    TestEntityStateAllocator entityStateAllocator;
    TestMpGame mpGame;
    bool isMultiplayer = true;
    bool isServer = true;
    int localClientNum = -1;
    int nextBotSeq = 1;

    void ClearState() {
        for ( int i = 0; i < MAX_GENTITIES; ++i ) {
            delete entities[ i ];
            entities[ i ] = nullptr;
            spawnIds[ i ] = i + 1;
        }
        serverInfo.Clear();
        serverInfo.SetInt( "si_maxPlayers", 8 );
        numClients = 0;
        for ( int i = 0; i < MAX_CLIENTS; ++i ) {
            userInfo[ i ].Clear();
            clientConnectionPending[ i ] = false;
            networkStore.clientAddresses[ i ].clear();
        }
        lastServerRunId = -1;
        isMultiplayer = true;
        isServer = true;
        localClientNum = -1;
        nextBotSeq = 1;
        g_artificialPlayerCount.SetInteger( 0 );
        g_artificialPlayersActive.SetInteger( 0 );
        bot_minPlayers.SetInteger( 0 );
        bot_withHumans.SetInteger( 0 );
    }

    void SimulateMapClear() {
        for ( int i = 0; i < MAX_GENTITIES; ++i ) {
            delete entities[ i ];
            entities[ i ] = nullptr;
        }
        numClients = 0;
        SyncActiveArtificialPlayers();
    }

    void Printf( const char *, ... ) {}
    bool CheatsOk( bool = true ) const { return true; }
    int GetSpawnId( const idEntity *ent ) const { return ent ? ent->entityNumber + 1 : 0; }
    void InitClientDeclRemap( int ) {}
    void FreeSnapshotsOlderThanSequence( int, int ) {}
    const idDict *GetUserInfo( int clientNum ) const { return &userInfo[ clientNum ]; }

    void SpawnPlayer( int clientNum ) {
        delete entities[ clientNum ];
        hhPlayer *p = new hhPlayer();
        p->entityNumber = clientNum;
        entities[ clientNum ] = p;
        if ( clientNum >= numClients ) {
            numClients = clientNum + 1;
        }
    }

    int NumArtificialPlayers() const {
        int count = 0;
        const int maxClients = serverInfo.GetInt( "si_maxPlayers" );
        for ( int i = 0; i < maxClients; ++i ) {
            if ( entities[ i ] && entities[ i ]->IsType( hhArtificialPlayer::Type ) ) {
                ++count;
            }
        }
        return count;
    }

    void SyncActiveArtificialPlayers() const {
        int count = 0;
        if ( isMultiplayer && isServer ) {
            for ( int i = 0; i < MAX_CLIENTS; ++i ) {
                if ( entities[ i ] && entities[ i ]->IsType( hhArtificialPlayer::Type ) ) {
                    ++count;
                }
            }
        }
        g_artificialPlayersActive.SetInteger( count );
    }

    bool SpawnArtificialPlayer( const char *characterName = nullptr, int = -1, bool autoFilled = false ) {
        SyncServerRunId();
        const int maxClients = serverInfo.GetInt( "si_maxPlayers" );
        int clientNum = 0;
        for ( ; clientNum < maxClients; ++clientNum ) {
            if ( !entities[ clientNum ] && !clientConnectionPending[ clientNum ] ) {
                break;
            }
        }
        if ( clientNum == maxClients ) {
            return false;
        }
        hhArtificialPlayer *bot = new hhArtificialPlayer();
        bot->entityNumber = clientNum;
        bot->SetBotAutoFilled( autoFilled );
        bot->botName = ( characterName && characterName[ 0 ] )
            ? characterName
            : ( "Bot" + std::to_string( nextBotSeq++ ) );
        entities[ clientNum ] = bot;
        userInfo[ clientNum ].Set( "ui_name", bot->botName.c_str() );
        if ( clientNum >= numClients ) {
            numClients = clientNum + 1;
        }
        SyncActiveArtificialPlayers();
        return true;
    }

    int RemoveArtificialPlayers( void ) {
        int removed = 0;
        while ( RemoveArtificialPlayer() ) {
            ++removed;
        }
        return removed;
    }

    void SyncServerRunId( void );
    bool RemoveArtificialPlayer( const char *name = nullptr,
        botRemovePreference_t preference = BOT_REMOVE_ANY,
        bool *removedAutoFilled = nullptr );
    void ReconcileArtificialPlayers( void );
    void ServerClientConnect( int clientNum );
    void ServerClientBegin( int clientNum );
    void ServerClientDisconnect( int clientNum );
};

idGameLocal gameLocal;

idEntity::~idEntity() {
    if ( entityNumber >= 0 && entityNumber < MAX_GENTITIES && gameLocal.entities[ entityNumber ] == this ) {
        gameLocal.entities[ entityNumber ] = nullptr;
    }
}

#if defined(_MSC_VER)
#pragma warning(push)
#pragma warning(disable: 4100)
#elif defined(__clang__) || defined(__GNUC__)
#pragma GCC diagnostic push
#pragma GCC diagnostic ignored "-Wunused-parameter"
#endif

/* @GAME_METHODS@ */

#if defined(_MSC_VER)
#pragma warning(pop)
#elif defined(__clang__) || defined(__GNUC__)
#pragma GCC diagnostic pop
#endif
'''

GAME_RECONCILE_MAIN = r'''
static void check( bool ok, const char *message ) {
    if ( !ok ) {
        throw std::runtime_error( message );
    }
}

static bool hasBotNamed( const char *name ) {
    const int maxClients = gameLocal.serverInfo.GetInt( "si_maxPlayers" );
    for ( int i = 0; i < maxClients; ++i ) {
        if ( gameLocal.entities[ i ] && gameLocal.entities[ i ]->IsType( hhArtificialPlayer::Type ) ) {
            const hhArtificialPlayer *bot = static_cast<const hhArtificialPlayer *>( gameLocal.entities[ i ] );
            if ( idStr::Icmp( bot->GetBotCharacterName(), name ) == 0 ) {
                return true;
            }
        }
    }
    return false;
}

static int findBotSlot( bool autoFilled ) {
    const int maxClients = gameLocal.serverInfo.GetInt( "si_maxPlayers" );
    for ( int i = 0; i < maxClients; ++i ) {
        if ( gameLocal.entities[ i ] && gameLocal.entities[ i ]->IsType( hhArtificialPlayer::Type ) ) {
            const hhArtificialPlayer *bot = static_cast<const hhArtificialPlayer *>( gameLocal.entities[ i ] );
            if ( bot->IsBotAutoFilled() == autoFilled ) {
                return i;
            }
        }
    }
    return -1;
}

static void tickReconcile( int frames ) {
    for ( int i = 0; i < frames; ++i ) {
        gameLocal.ReconcileArtificialPlayers();
    }
}

int main() {
    try {
        // 1. Stale clientConnectionPending across killServer / spawnServer on dedicated server:
        // Kill() clears async clients and skips ServerClientDisconnect, then Spawn()
        // increments net_serverRunId. The new empty server must drop stale pending flags
        // so bot_withHumans does not spawn bots on an empty server.
        gameLocal.ClearState();
        cvarStore.SetInt( "net_serverRunId", 1 );
        bot_minPlayers.SetInteger( 4 );
        bot_withHumans.SetInteger( 1 );
        networkStore.clientAddresses[ 0 ] = "203.0.113.10:27005";
        gameLocal.ServerClientConnect( 0 );
        check( gameLocal.clientConnectionPending[ 0 ], "connect did not mark slot 0 pending" );
        tickReconcile( 5 );
        check( gameLocal.NumArtificialPlayers() == 3 && g_artificialPlayersActive.GetInteger() == 3,
               "pending remote human did not keep bot_minPlayers filled while loading" );

        // Simulate Kill() -> MapShutdown() (no ServerClientDisconnect) -> Spawn() (runId 2).
        gameLocal.SimulateMapClear();
        networkStore.clientAddresses[ 0 ].clear();
        cvarStore.SetInt( "net_serverRunId", 2 );
        check( gameLocal.clientConnectionPending[ 0 ], "test setup expects stale pending flag before runId sync" );
        tickReconcile( 5 );
        check( !gameLocal.clientConnectionPending[ 0 ], "stale pending flag survived new net_serverRunId" );
        check( gameLocal.NumArtificialPlayers() == 0 && g_artificialPlayersActive.GetInteger() == 0,
               "stale pending flag across server restart spawned bots on an empty server" );

        // 2. Belt-and-suspenders live address re-validation within the same server run:
        // pending slots with "", "bot", "bad", or an existing bot entity must be cleared.
        for ( const char *badAddr : { "", "bot", "bad" } ) {
            gameLocal.clientConnectionPending[ 1 ] = true;
            networkStore.clientAddresses[ 1 ] = badAddr;
            tickReconcile( 2 );
            check( !gameLocal.clientConnectionPending[ 1 ],
                   "ReconcileArtificialPlayers did not clear pending slot with non-remote-human address" );
            check( gameLocal.NumArtificialPlayers() == 0,
                   "non-remote-human pending slot kept bot_withHumans active" );
        }
        check( gameLocal.SpawnArtificialPlayer( "Phantom" ), "could not spawn test bot in slot 0" );
        gameLocal.clientConnectionPending[ 0 ] = true;
        networkStore.clientAddresses[ 0 ] = "203.0.113.11:27005";
        tickReconcile( 2 );
        check( !gameLocal.clientConnectionPending[ 0 ], "pending flag on bot-occupied slot was not cleared" );
        check( gameLocal.NumArtificialPlayers() == 0, "bot-occupied pending slot was miscounted as human" );
        networkStore.clientAddresses[ 0 ].clear();

        // 3. Map change within the SAME server run must preserve pending remote humans:
        // InitClient() -> ServerClientConnect() runs before InitFromNewMap(), and
        // net_serverRunId does not change.
        gameLocal.ClearState();
        cvarStore.SetInt( "net_serverRunId", 3 );
        bot_minPlayers.SetInteger( 4 );
        bot_withHumans.SetInteger( 1 );
        networkStore.clientAddresses[ 0 ] = "198.51.100.7:27005";
        gameLocal.ServerClientConnect( 0 );
        gameLocal.SimulateMapClear();
        gameLocal.SyncServerRunId(); // same net_serverRunId during InitFromNewMap
        check( gameLocal.clientConnectionPending[ 0 ], "map change on same server cleared pending remote human" );
        tickReconcile( 5 );
        check( gameLocal.NumArtificialPlayers() == 3, "pending human across map change did not keep 3 fill bots" );
        gameLocal.ServerClientBegin( 0 );
        check( !gameLocal.clientConnectionPending[ 0 ], "ServerClientBegin did not clear pending flag" );
        tickReconcile( 3 );
        check( gameLocal.NumArtificialPlayers() == 3, "human begin changed expected fill bot count" );
        gameLocal.ServerClientDisconnect( 0 );
        networkStore.clientAddresses[ 0 ].clear();
        tickReconcile( 5 );
        check( gameLocal.NumArtificialPlayers() == 0 && g_artificialPlayersActive.GetInteger() == 0,
               "bots did not drain after last human disconnected" );

        // 4. Listen server start & map change: stale remote pending slot from a prior server
        // is cleared, while the local host (whose GetClientAddress is "") is counted properly.
        gameLocal.ClearState();
        cvarStore.SetInt( "net_serverRunId", 4 );
        bot_minPlayers.SetInteger( 4 );
        bot_withHumans.SetInteger( 1 );
        gameLocal.SyncServerRunId();
        // Leave stale pending slot 1 from run 4, then kill -> new listen server run 5.
        gameLocal.clientConnectionPending[ 1 ] = true;
        cvarStore.SetInt( "net_serverRunId", 5 );
        gameLocal.localClientNum = 0;
        networkStore.clientAddresses[ 0 ].clear(); // CopyClientAddress returns "" for localClientNum
        networkStore.clientAddresses[ 1 ].clear();
        gameLocal.ServerClientConnect( 0 ); // InitLocalClient(0)
        check( !gameLocal.clientConnectionPending[ 1 ], "new listen server kept stale remote pending slot" );
        check( gameLocal.clientConnectionPending[ 0 ], "new listen server did not reserve host slot" );
        gameLocal.SyncServerRunId(); // InitFromNewMap sees runId already synced to 5
        check( gameLocal.clientConnectionPending[ 0 ], "InitFromNewMap wiped new listen server host slot" );
        tickReconcile( 2 );
        check( gameLocal.NumArtificialPlayers() == 0, "listen server spawned bots before host entity existed" );
        gameLocal.ServerClientBegin( 0 ); // BeginLocalClient()
        check( !gameLocal.clientConnectionPending[ 0 ], "host begin did not clear host pending flag" );
        tickReconcile( 5 );
        check( gameLocal.NumArtificialPlayers() == 3, "listen server host was miscounted with bot_withHumans" );
        // Even if slot 0 were spuriously marked pending while host exists, host must still count once.
        gameLocal.clientConnectionPending[ 0 ] = true;
        tickReconcile( 2 );
        check( !gameLocal.clientConnectionPending[ 0 ] && gameLocal.NumArtificialPlayers() == 3,
               "stale pending flag on listen server host miscounted host" );

        // Listen server map change (same runId 5) with host (slot 0) + remote human loading (slot 1).
        networkStore.clientAddresses[ 1 ] = "198.51.100.8:27005";
        gameLocal.ServerClientConnect( 0 );
        gameLocal.ServerClientConnect( 1 );
        gameLocal.SimulateMapClear();
        gameLocal.SyncServerRunId();
        gameLocal.ServerClientBegin( 0 );
        check( !gameLocal.clientConnectionPending[ 0 ] && gameLocal.clientConnectionPending[ 1 ],
               "listen server map change lost remote pending slot" );
        tickReconcile( 5 );
        check( gameLocal.NumArtificialPlayers() == 2,
               "listen server map change did not count host + pending remote human as 2 people" );

        // 5. addbot while bot_minPlayers autofill bots are active must NOT convert
        // autofill bots into permanent bots; when the last human leaves, only the
        // manual bot stays.
        gameLocal.ClearState();
        cvarStore.SetInt( "net_serverRunId", 6 );
        bot_minPlayers.SetInteger( 4 );
        bot_withHumans.SetInteger( 1 );
        networkStore.clientAddresses[ 0 ] = "198.51.100.20:27005";
        gameLocal.ServerClientConnect( 0 );
        gameLocal.ServerClientBegin( 0 );
        tickReconcile( 5 );
        check( gameLocal.NumArtificialPlayers() == 3 && g_artificialPlayerCount.GetInteger() == 0,
               "baseline autofill with 1 human did not leave g_artificialPlayerCount at 0" );
        Cmd_AddBot_f( idCmdArgs{ "addbot", "Tommy", "5" } );
        check( g_artificialPlayerCount.GetInteger() == 1,
               "addbot converted autofill bots into permanent g_artificialPlayerCount" );
        check( hasBotNamed( "Tommy" ), "addbot did not spawn Tommy" );
        tickReconcile( 5 );
        check( gameLocal.NumArtificialPlayers() == 3 && hasBotNamed( "Tommy" ),
               "reconciler evicted manual Tommy instead of an autofill bot" );
        gameLocal.ServerClientDisconnect( 0 );
        networkStore.clientAddresses[ 0 ].clear();
        tickReconcile( 5 );
        check( gameLocal.NumArtificialPlayers() == 1 && g_artificialPlayerCount.GetInteger() == 1 &&
               hasBotNamed( "Tommy" ),
               "autofill bots did not drain after last human left while preserving manual Tommy" );
        Cmd_RemoveBot_f( idCmdArgs{ "removebot" } );
        check( gameLocal.NumArtificialPlayers() == 0 && g_artificialPlayerCount.GetInteger() == 0 &&
               g_artificialPlayersActive.GetInteger() == 0,
               "removebot did not remove last manual bot and drop count to 0" );
        Cmd_RemoveBot_f( idCmdArgs{ "removebot" } );
        check( g_artificialPlayerCount.GetInteger() == 0,
               "removebot on empty server dropped g_artificialPlayerCount below 0" );

        // 6. removebot on autofill bots must NOT lock in the remaining autofill bots.
        gameLocal.ClearState();
        cvarStore.SetInt( "net_serverRunId", 7 );
        bot_minPlayers.SetInteger( 4 );
        bot_withHumans.SetInteger( 1 );
        networkStore.clientAddresses[ 0 ] = "198.51.100.21:27005";
        gameLocal.ServerClientConnect( 0 );
        gameLocal.ServerClientBegin( 0 );
        tickReconcile( 5 );
        check( gameLocal.NumArtificialPlayers() == 3 && g_artificialPlayerCount.GetInteger() == 0,
               "autofill setup failed before removebot check" );
        Cmd_RemoveBot_f( idCmdArgs{ "removebot" } );
        check( g_artificialPlayerCount.GetInteger() == 0,
               "removebot locked in remaining autofill bots into g_artificialPlayerCount" );
        tickReconcile( 3 );
        check( gameLocal.NumArtificialPlayers() == 3, "bot_minPlayers did not refill after removing autofill bot" );
        gameLocal.ServerClientDisconnect( 0 );
        networkStore.clientAddresses[ 0 ].clear();
        tickReconcile( 5 );
        check( gameLocal.NumArtificialPlayers() == 0 && g_artificialPlayersActive.GetInteger() == 0,
               "autofill bots did not drain after removebot + human disconnect" );

        // 7. Mixed manual + autofill: removing a named autofill bot preserves the manual bot,
        // while an unnamed removebot undoes the manual bot even if an autofill bot sits in a higher slot.
        gameLocal.ClearState();
        cvarStore.SetInt( "net_serverRunId", 8 );
        bot_minPlayers.SetInteger( 4 );
        bot_withHumans.SetInteger( 1 );
        networkStore.clientAddresses[ 0 ] = "198.51.100.22:27005";
        gameLocal.ServerClientConnect( 0 );
        gameLocal.ServerClientBegin( 0 );
        tickReconcile( 5 );
        Cmd_AddBot_f( idCmdArgs{ "addbot", "Tommy" } );
        tickReconcile( 3 );
        check( g_artificialPlayerCount.GetInteger() == 1 && hasBotNamed( "Tommy" ),
               "mixed roster setup failed" );
        const int autoSlot = findBotSlot( true );
        check( autoSlot >= 0, "expected at least one autofill bot in mixed roster" );
        const std::string autoName = static_cast<hhArtificialPlayer *>( gameLocal.entities[ autoSlot ] )->GetBotCharacterName();
        Cmd_RemoveBot_f( idCmdArgs{ "removebot", autoName.c_str() } );
        check( g_artificialPlayerCount.GetInteger() == 1 && hasBotNamed( "Tommy" ),
               "removing named autofill bot unexpectedly dropped manual count or manual bot" );
        tickReconcile( 3 ); // spawns replacement autofill bot in highest free slot
        Cmd_RemoveBot_f( idCmdArgs{ "removebot" } );
        check( g_artificialPlayerCount.GetInteger() == 0 && !hasBotNamed( "Tommy" ),
               "unnamed removebot did not undo the manual bot in a mixed roster" );
        gameLocal.ServerClientDisconnect( 0 );
        networkStore.clientAddresses[ 0 ].clear();
        tickReconcile( 5 );
        check( gameLocal.NumArtificialPlayers() == 0, "mixed roster did not drain after manual bot was removed" );

        // 8. spawnArtificialPlayer matches addbot (does not promote autofill bots).
        gameLocal.ClearState();
        cvarStore.SetInt( "net_serverRunId", 9 );
        bot_minPlayers.SetInteger( 4 );
        bot_withHumans.SetInteger( 1 );
        networkStore.clientAddresses[ 0 ] = "198.51.100.23:27005";
        gameLocal.ServerClientConnect( 0 );
        gameLocal.ServerClientBegin( 0 );
        tickReconcile( 5 );
        Cmd_SpawnArtificialPlayer_f( idCmdArgs{ "spawnArtificialPlayer" } );
        check( g_artificialPlayerCount.GetInteger() == 1,
               "spawnArtificialPlayer promoted autofill bots into g_artificialPlayerCount" );
        gameLocal.ServerClientDisconnect( 0 );
        networkStore.clientAddresses[ 0 ].clear();
        tickReconcile( 5 );
        check( gameLocal.NumArtificialPlayers() == 1 && g_artificialPlayerCount.GetInteger() == 1,
               "spawnArtificialPlayer did not leave exactly 1 manual bot after human left" );

        // 9. ServerClientConnect displacing an autofill vs manual bot.
        gameLocal.ClearState();
        cvarStore.SetInt( "net_serverRunId", 10 );
        bot_minPlayers.SetInteger( 4 );
        bot_withHumans.SetInteger( 1 );
        networkStore.clientAddresses[ 0 ] = "198.51.100.24:27005";
        gameLocal.ServerClientConnect( 0 );
        gameLocal.ServerClientBegin( 0 );
        tickReconcile( 5 );
        Cmd_AddBot_f( idCmdArgs{ "addbot", "Tommy" } );
        tickReconcile( 3 );
        const int displacedAutoSlot = findBotSlot( true );
        const int displacedManualSlot = findBotSlot( false );
        check( displacedAutoSlot >= 0 && displacedManualSlot >= 0, "expected both autofill and manual slots" );
        networkStore.clientAddresses[ displacedAutoSlot ] = "198.51.100.25:27005";
        gameLocal.ServerClientConnect( displacedAutoSlot );
        check( g_artificialPlayerCount.GetInteger() == 1,
               "displacing an autofill bot unexpectedly lowered g_artificialPlayerCount" );
        networkStore.clientAddresses[ displacedManualSlot ] = "198.51.100.26:27005";
        gameLocal.ServerClientConnect( displacedManualSlot );
        check( g_artificialPlayerCount.GetInteger() == 0,
               "displacing a manual bot did not lower g_artificialPlayerCount" );

        // 10. Plain g_artificialPlayerCount / bot_withHumans 0 compatibility & direct cvar override.
        gameLocal.ClearState();
        cvarStore.SetInt( "net_serverRunId", 11 );
        bot_minPlayers.SetInteger( 0 );
        bot_withHumans.SetInteger( 0 );
        Cmd_AddBot_f( idCmdArgs{ "addbot", "Jen" } );
        Cmd_AddBot_f( idCmdArgs{ "addbot", "Becky" } );
        check( g_artificialPlayerCount.GetInteger() == 2 && gameLocal.NumArtificialPlayers() == 2,
               "plain addbot with bot_minPlayers 0 broke" );
        Cmd_RemoveBot_f( idCmdArgs{ "removebot" } );
        check( g_artificialPlayerCount.GetInteger() == 1 && gameLocal.NumArtificialPlayers() == 1,
               "plain removebot with bot_minPlayers 0 broke" );
        Cmd_RemoveBots_f( idCmdArgs{ "removebots" } );
        check( g_artificialPlayerCount.GetInteger() == 0 && gameLocal.NumArtificialPlayers() == 0,
               "removebots did not zero g_artificialPlayerCount" );

        // Direct cvar raise over autofill bots followed by human leave + removebot:
        // removebot must cap g_artificialPlayerCount to remaining bots so the removed bot stays gone.
        gameLocal.ClearState();
        cvarStore.SetInt( "net_serverRunId", 12 );
        bot_minPlayers.SetInteger( 4 );
        bot_withHumans.SetInteger( 1 );
        networkStore.clientAddresses[ 0 ] = "198.51.100.27:27005";
        gameLocal.ServerClientConnect( 0 );
        gameLocal.ServerClientBegin( 0 );
        tickReconcile( 5 );
        g_artificialPlayerCount.SetInteger( 2 );
        gameLocal.ServerClientDisconnect( 0 );
        networkStore.clientAddresses[ 0 ].clear();
        tickReconcile( 5 );
        check( gameLocal.NumArtificialPlayers() == 2 && g_artificialPlayerCount.GetInteger() == 2,
               "direct g_artificialPlayerCount 2 did not hold 2 bots after human left" );
        Cmd_RemoveBot_f( idCmdArgs{ "removebot" } );
        check( g_artificialPlayerCount.GetInteger() == 1 && gameLocal.NumArtificialPlayers() == 1,
               "removebot after direct g_artificialPlayerCount raise did not lower count" );
        tickReconcile( 3 );
        check( gameLocal.NumArtificialPlayers() == 1,
               "reconciler respawned a bot removed after direct g_artificialPlayerCount raise" );

        gameLocal.ClearState();
        std::puts( "game bot reconcile pending lifecycle: PASS" );
        return 0;
    } catch ( const std::exception &e ) {
        std::fprintf( stderr, "FAIL: %s\n", e.what() );
        return 1;
    }
}
'''


def strip_comments(text: str) -> str:
    return re.sub(r"//[^\n]*|/\*.*?\*/", "", text, flags=re.S)


def verify_static_wiring() -> None:
    common_h = (ROOT / "src/framework/Common.h").read_text(encoding="utf-8")
    require("int openQ4_GetAsyncThreadSleepMsec( void );" in common_h, "Common.h must declare openQ4_GetAsyncThreadSleepMsec")

    for rel in ("src/sys/linux/main.cpp", "src/sys/macos/macos_compat.mm"):
        body = function_body(strip_comments((ROOT / rel).read_text(encoding="utf-8")), "void Sys_AsyncThread(")
        require("usleep( openQ4_GetAsyncThreadSleepMsec() * 1000 );" in body, f"{rel} Sys_AsyncThread must use openQ4_GetAsyncThreadSleepMsec()")

    async_server = strip_comments((ROOT / "src/framework/async/AsyncServer.cpp").read_text(encoding="utf-8"))
    should_pause = function_body(async_server, "bool idAsyncServer::ShouldPauseEmptyDedicated(")
    require("gameFrame == 0" in should_pause, "ShouldPauseEmptyDedicated must wait until the initial post-load game frame runs")
    require("bot_withHumans" in should_pause, "ShouldPauseEmptyDedicated must honour bot_withHumans")
    require("bot_minPlayers" in should_pause, "ShouldPauseEmptyDedicated must still honour bot_minPlayers")

    exec_map_change = function_body(async_server, "void idAsyncServer::ExecuteMapChange(")
    require("gameFrame = 0;" in exec_map_change, "ExecuteMapChange must reset gameFrame to 0 on every map load")
    require("fileSystem->UpdatePureServerChecksums(" in exec_map_change, "ExecuteMapChange must lock pure checksums")

    mp_game = strip_comments((ROOT / "src/game/MultiplayerGame.cpp").read_text(encoding="utf-8"))
    mp_run = function_body(mp_game, "void idMultiplayerGame::Run(")
    require("pureReady = true;" in mp_run, "idMultiplayerGame::Run must set pureReady on the first server frame")

    game_local = strip_comments((ROOT / "src/game/Game_local.cpp").read_text(encoding="utf-8"))
    require('idCVar g_artificialPlayersActive( "g_artificialPlayersActive", "0", CVAR_GAME | CVAR_INTEGER | CVAR_NOCHEAT | CVAR_ROM,' in game_local,
            "Game_local.cpp must declare internal g_artificialPlayersActive")
    for sig in (
        "void idGameLocal::Shutdown(",
        "void idGameLocal::InitFromNewMap(",
        "void idGameLocal::MapClear(",
        "bool idGameLocal::SpawnArtificialPlayer(",
        "void idGameLocal::ReconcileArtificialPlayers(",
    ):
        require("SyncActiveArtificialPlayers();" in function_body(game_local, sig),
                f"{sig} must keep g_artificialPlayersActive in sync")
    reconcile = function_body(game_local, "void idGameLocal::ReconcileArtificialPlayers(")
    require("SyncServerRunId();" in reconcile, "ReconcileArtificialPlayers must sync net_serverRunId")
    require("IsRemoteHumanClientAddress(" in reconcile, "ReconcileArtificialPlayers must re-validate pending client addresses")
    require("bot_withHumans.GetBool()" in reconcile, "ReconcileArtificialPlayers must honour bot_withHumans")
    require("numPeople > 0" in reconcile, "ReconcileArtificialPlayers must keep Minimum Players fill while a human is present")
    require("SyncServerRunId();" in function_body(game_local, "void idGameLocal::InitFromNewMap("),
            "InitFromNewMap must sync net_serverRunId on server map start")

    game_network = strip_comments((ROOT / "src/game/Game_network.cpp").read_text(encoding="utf-8"))
    allow_client = function_body(game_network, "allowReply_t idGameLocal::ServerAllowClient(")
    require('serverInfo.GetInt( "si_pure" ) && !mpGame.IsPureReady()' in allow_client,
            "ServerAllowClient must keep the pureReady guard intact")
    require('"#str_07139"' in allow_client and "ALLOW_NOTYET" in allow_client,
            "ServerAllowClient must still return ALLOW_NOTYET (#str_07139) while pureReady is false")
    require("SyncServerRunId();" in function_body(game_network, "void idGameLocal::ServerClientConnect("),
            "ServerClientConnect must sync net_serverRunId before marking a slot pending")
    for sig in (
        "void idGameLocal::ServerClientConnect(",
        "void idGameLocal::ServerClientDisconnect(",
    ):
        require("SyncActiveArtificialPlayers();" in function_body(game_network, sig),
                f"{sig} must keep g_artificialPlayersActive in sync")


def build_server_source() -> str:
    server = (ROOT / "src/framework/async/AsyncServer.cpp").read_text(encoding="utf-8")
    idle_const = re.search(r"^const int DEDICATED_IDLE_PACKET_MSEC\s*=\s*\d+;", server, re.M)
    require(idle_const is not None, "Missing DEDICATED_IDLE_PACKET_MSEC in AsyncServer.cpp")
    elapsed_fn = function_body(server, "static ID_INLINE std::uint32_t AsyncServer_Elapsed(")
    should_pause = function_body(server, "bool idAsyncServer::ShouldPauseEmptyDedicated(")
    run_frame = function_body(server, "void idAsyncServer::RunFrame(")
    return (
        SERVER_SUPPORT
        .replace("/* @SERVER_CONST_AND_HELPERS@ */", idle_const.group(0) + "\n\n" + elapsed_fn)
        .replace("/* @SERVER_METHODS@ */", should_pause + "\n\n" + run_frame)
        + SERVER_MAIN
    )


def build_timer_source() -> str:
    common_cpp = (ROOT / "src/framework/Common.cpp").read_text(encoding="utf-8")
    common_h = (ROOT / "src/framework/Common.h").read_text(encoding="utf-8")
    linux_main = (ROOT / "src/sys/linux/main.cpp").read_text(encoding="utf-8")
    interval = definition(common_h, "GetUserCmdMsecFloat")
    funcs = "\n\n".join((
        function_body(common_cpp, "void idCommonLocal::Async("),
        function_body(common_cpp, "int openQ4_GetAsyncThreadSleepMsec("),
        function_body(linux_main, "void Sys_AsyncThread("),
    ))
    return (
        TIMER_SUPPORT
        .replace("/* @USERCMD_INTERVAL@ */", interval)
        .replace("/* @TIMER_FUNCTIONS@ */", funcs)
        + TIMER_MAIN
    )


def build_game_reconcile_source() -> str:
    game_local = (ROOT / "src/game/Game_local.cpp").read_text(encoding="utf-8")
    game_network = (ROOT / "src/game/Game_network.cpp").read_text(encoding="utf-8")
    sys_cmds = (ROOT / "src/game/gamesys/SysCmds.cpp").read_text(encoding="utf-8")
    helpers = function_body(game_local, "static bool IsRemoteHumanClientAddress(")
    methods = "\n\n".join((
        function_body(game_local, "void idGameLocal::SyncServerRunId("),
        function_body(game_local, "bool idGameLocal::RemoveArtificialPlayer("),
        function_body(game_local, "void idGameLocal::ReconcileArtificialPlayers("),
        function_body(game_network, "void idGameLocal::ServerClientConnect("),
        function_body(game_network, "void idGameLocal::ServerClientBegin("),
        function_body(game_network, "void idGameLocal::ServerClientDisconnect("),
        function_body(sys_cmds, "void Cmd_SpawnArtificialPlayer_f("),
        function_body(sys_cmds, "static bool BotCommandServerOk("),
        function_body(sys_cmds, "static void Cmd_AddBot_f("),
        function_body(sys_cmds, "static void Cmd_RemoveBot_f("),
        function_body(sys_cmds, "static void Cmd_RemoveBots_f("),
    ))
    return (
        GAME_RECONCILE_SUPPORT
        .replace("/* @GAME_HELPERS@ */", helpers)
        .replace("/* @GAME_METHODS@ */", methods)
        + GAME_RECONCILE_MAIN
    )


def run_cpp(compiler: str | None, directory: Path, name: str, source: str) -> None:
    cpp = directory / f"{name}.cpp"
    exe = directory / (f"{name}.exe" if os.name == "nt" else name)
    cpp.write_text(source, encoding="utf-8")
    if compiler is not None:
        subprocess.run([compiler, "-std=c++17", "-Wall", "-Wextra", "-Werror", str(cpp), "-o", str(exe)], check=True, timeout=60)
        subprocess.run([str(exe)], check=True, timeout=30)
        if sys.platform != "win32":
            ub_exe = directory / f"{name}_ubsan"
            probe = subprocess.run(
                [compiler, "-std=c++17", "-fsanitize=undefined", "-fno-sanitize-recover=all", str(cpp), "-o", str(ub_exe)],
                capture_output=True,
                text=True,
                timeout=60,
            )
            if probe.returncode == 0:
                subprocess.run([str(ub_exe)], check=True, timeout=30)
    else:
        devcmd = ROOT / "tools/build/openpr06_devcmd.cmd"
        cmd = directory / f"build_{name}.cmd"
        cmd.write_text(
            f'@echo off\r\ncall "{devcmd}" >nul || exit /b 1\r\n'
            f'cl /nologo /std:c++17 /EHsc /W4 /WX "{cpp}" /Fe:"{exe}" || exit /b 1\r\n',
            encoding="ascii",
        )
        subprocess.run(["cmd.exe", "/c", str(cmd)], check=True, timeout=120)
        subprocess.run([str(exe)], check=True, timeout=30)


def main() -> int:
    verify_static_wiring()
    compiler = next((p for name in ("clang++", "g++", "c++") if (p := shutil.which(name))), None)
    if compiler is None and os.name != "nt":
        raise RuntimeError("a C++17 compiler is required")
    temp = ROOT / ".tmp"
    temp.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="dedicated-idle-", dir=temp) as directory:
        path = Path(directory)
        run_cpp(compiler, path, "server_idle", build_server_source())
        run_cpp(compiler, path, "async_timer", build_timer_source())
        run_cpp(compiler, path, "game_bot_reconcile", build_game_reconcile_source())
    print("async_dedicated_idle_contract: ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
